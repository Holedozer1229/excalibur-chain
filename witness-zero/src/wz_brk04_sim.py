#!/usr/bin/env python3
"""BRK-04 protocol-dynamics simulation runner (stdlib only).

Unified from the two disagreeing pasted implementations. Honest
label: the dynamics are a regret-vs-current heuristic -- cumulative
payoff advantage over the current regime, sampled proportionally.
That is not game-theoretic regret matching and proves nothing about
equilibria; it is a scenario-exploration tool.

Scenario JSON payoffs are authoritative; DEFAULT_REGIMES mirrors the
supplied genesis-schism scenario. The event-override predicate
resolves dotted paths through nested shard_state objects.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import random
import re
import sqlite3
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

FACTIONS = ("pinners", "walkers", "folded", "unmapped")
SCHISM_ID = "regime_6_genesis_schism"
ESCROW_ID = "regime_1_escrow_truce"

DEFAULT_REGIMES: List[Dict[str, Any]] = [
    {"id": ESCROW_ID, "label": "Escrow Truce",
     "payoffs": {"pinners": 3, "walkers": 4, "folded": 1, "unmapped": 3}},
    {"id": "regime_2_root_rotation_breakout", "label": "Root Rotation",
     "payoffs": {"pinners": -2, "walkers": 3, "folded": 2, "unmapped": 4}},
    {"id": "regime_3_physical_boom", "label": "Physical Boom",
     "payoffs": {"pinners": 2, "walkers": 2, "folded": 2, "unmapped": -3}},
    {"id": "regime_4_eviction_trap", "label": "Eviction Trap",
     "payoffs": {"pinners": 1, "walkers": -3, "folded": -2, "unmapped": 1}},
    {"id": "regime_5_audit_deadlock", "label": "Audit Deadlock",
     "payoffs": {"pinners": -3, "walkers": -1, "folded": -4, "unmapped": 2}},
    {"id": SCHISM_ID, "label": "Genesis Schism",
     "payoffs": {"pinners": -4, "walkers": 2, "folded": 4, "unmapped": 5}},
]


@dataclass(frozen=True)
class Regime:
    id: str
    label: str
    payoffs: Dict[str, float]


def load_regimes(scenario: Dict[str, Any]) -> List[Regime]:
    raw = scenario.get("regimes") or DEFAULT_REGIMES
    regimes: List[Regime] = []
    seen = set()
    for item in raw:
        rid = item.get("id")
        if not isinstance(rid, str) or not rid or rid in seen:
            raise ValueError(f"Invalid or duplicate regime id: {rid!r}")
        seen.add(rid)
        payoffs = item.get("payoffs", {})
        parsed: Dict[str, float] = {}
        for faction in FACTIONS:
            value = payoffs.get(faction, 0)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise ValueError(f"Payoff {rid}.{faction} is not numeric")
            parsed[faction] = float(value)
        regimes.append(Regime(rid, str(item.get("label", rid)), parsed))
    if not regimes:
        raise ValueError("Scenario has no regimes")
    return regimes


_CLAUSE = re.compile(
    r"^\s*shard_state((?:\.[A-Za-z0-9_]+)+)\s*(>=|<=|==|!=|>|<)\s*(.+?)\s*$"
)


def eval_predicate(expr: str, scenario: Dict[str, Any]) -> bool:
    """Evaluate `shard_state.a.b <op> value` clauses joined by ' and '."""
    if not expr or not expr.strip():
        return False
    for clause in expr.split(" and "):
        match = _CLAUSE.match(clause)
        if not match:
            return False
        path, op, rhs_raw = match.groups()
        node: Any = scenario.get("shard_state", {})
        for key in path.lstrip(".").split("."):
            if not isinstance(node, dict) or key not in node:
                return False
            node = node[key]
        if len(rhs_raw) >= 2 and rhs_raw[0] == rhs_raw[-1] and rhs_raw[0] in "'\"":
            rhs: Any = rhs_raw[1:-1]
        else:
            try:
                rhs = int(rhs_raw)
            except ValueError:
                try:
                    rhs = float(rhs_raw)
                except ValueError:
                    rhs = rhs_raw
        try:
            ok = {
                ">=": node >= rhs, "<=": node <= rhs, "==": node == rhs,
                "!=": node != rhs, ">": node > rhs, "<": node < rhs,
            }[op]
        except TypeError:
            return False
        if not ok:
            return False
    return True


def select_event_override(
    scenario: Dict[str, Any], regimes: Sequence[Regime]
) -> Optional[Regime]:
    ids = {r.id for r in regimes}
    overrides = (
        scenario.get("runner_constraints", {}).get("event_overrides", [])
    )
    for ov in overrides:
        if eval_predicate(str(ov.get("when", "")), scenario):
            cand = ov.get("activate_regime_id")
            if cand in ids:
                return next(r for r in regimes if r.id == cand)
    return None


def _effective_payoff(
    regime: Regime, faction: str, legacy_penalty: float
) -> float:
    base = regime.payoffs[faction]
    if legacy_penalty == 0.0 or regime.id == SCHISM_ID:
        return base
    multiplier = {
        "pinners": 1.0, "walkers": 0.5, "folded": 0.25, "unmapped": 0.0,
    }[faction]
    return base - legacy_penalty * multiplier


def _weighted_index(weights: Sequence[float], rng: random.Random) -> int:
    total = sum(max(0.0, w) for w in weights)
    if total <= 0.0:
        return rng.randrange(len(weights))
    pick = rng.uniform(0.0, total)
    acc = 0.0
    for i, w in enumerate(weights):
        acc += max(0.0, w)
        if pick <= acc:
            return i
    return len(weights) - 1


def simulate_run(
    scenario: Dict[str, Any],
    *,
    seed: int = 20261218,
    rounds: int = 200,
    coalition_weight: float = 0.25,
    stay_weight: float = 0.0,
    shock: Optional[str] = None,
    breaker_toll_tax: float = -5.0,
    no_breaker: bool = False,
    schism_cooldown: int = 0,
    legacy_penalty: float = 2.0,
    post_schism_decay: float = 0.92,
    initial_regime_id: Optional[str] = None,
) -> Dict[str, Any]:
    if not isinstance(rounds, int) or rounds < 1:
        raise ValueError("rounds must be a positive int")
    if schism_cooldown < 0:
        raise ValueError("schism_cooldown must be >= 0")
    regimes = load_regimes(scenario)
    ids = [r.id for r in regimes]
    idx_of = {rid: i for i, rid in enumerate(ids)}
    escrow_id = ESCROW_ID if ESCROW_ID in idx_of else ids[0]
    override = select_event_override(scenario, regimes)
    override_applied = override is not None
    rng = random.Random(seed)

    counts = {rid: 0 for rid in ids}
    payoff_sums = {f: 0.0 for f in FACTIONS}

    def finish(switches: int, breaker_trips: int, cooldown_used: int,
               final_id: str, penalty: float) -> Dict[str, Any]:
        return {
            "seed": seed, "rounds": rounds, "switches": switches,
            "breaker_trips": breaker_trips,
            "override_applied": override_applied,
            "forced_regime": override.id if override else None,
            "cooldown_rounds_used": cooldown_used,
            "final_legacy_penalty": round(penalty, 6),
            "final_regime": final_id,
            "shares": {rid: counts[rid] / rounds for rid in ids},
            "distribution": {rid: round(counts[rid] / rounds, 4)
                             for rid in ids},
            "avg_payoffs": {f: payoff_sums[f] / rounds for f in FACTIONS},
        }

    # Permanent schism override: no cooldown configured.
    if override is not None and override.id == SCHISM_ID and schism_cooldown <= 0:
        counts[SCHISM_ID] = rounds
        for f in FACTIONS:
            payoff_sums[f] = override.payoffs[f] * rounds
        return finish(0, 0, rounds, SCHISM_ID, 0.0)

    if override is not None:
        curr_idx = idx_of[override.id]
    elif initial_regime_id is not None:
        if initial_regime_id not in idx_of:
            raise ValueError(f"Unknown initial regime: {initial_regime_id!r}")
        curr_idx = idx_of[initial_regime_id]
    else:
        curr_idx = idx_of[escrow_id]

    cooldown_left = (
        min(schism_cooldown, rounds)
        if override is not None and override.id == SCHISM_ID else 0
    )
    active_penalty = float(legacy_penalty) if cooldown_left > 0 else 0.0
    cum_regret: Dict[str, List[float]] = {
        f: [0.0] * len(regimes) for f in FACTIONS
    }
    switches = 0
    breaker_trips = 0
    cooldown_used = 0
    drift_streak = 0

    for t in range(1, rounds + 1):
        curr = regimes[curr_idx]
        counts[curr.id] += 1
        for f in FACTIONS:
            payoff_sums[f] += _effective_payoff(curr, f, active_penalty)

        if cooldown_left > 0:
            cooldown_left -= 1
            cooldown_used += 1
            if cooldown_left == 0 and t < rounds:
                curr_idx = idx_of[escrow_id]
                switches += 1
            continue

        if shock == "leaked_builder_drift":
            drift_streak += 1
            if not no_breaker and drift_streak >= 12 and t % 40 == 0:
                breaker_trips += 1
                # Toll penalizes escrow weight; it is not a reward.
                for f in FACTIONS:
                    cum_regret[f][idx_of[escrow_id]] = max(
                        0.0,
                        cum_regret[f][idx_of[escrow_id]]
                        - abs(breaker_toll_tax),
                    )

        curr_eff = {f: _effective_payoff(curr, f, active_penalty)
                    for f in FACTIONS}
        curr_welfare = sum(curr_eff.values())
        weights: List[float] = []
        for j, cand in enumerate(regimes):
            cand_eff = {f: _effective_payoff(cand, f, active_penalty)
                        for f in FACTIONS}
            welfare_delta = sum(cand_eff.values()) - curr_welfare
            regret_sum = 0.0
            for f in FACTIONS:
                cum_regret[f][j] = max(
                    0.0,
                    cum_regret[f][j]
                    + (cand_eff[f] - curr_eff[f])
                    + coalition_weight * welfare_delta,
                )
                regret_sum += cum_regret[f][j]
            if j == curr_idx:
                regret_sum += stay_weight
            weights.append(max(0.0, regret_sum))

        next_idx = _weighted_index(weights, rng)
        if next_idx != curr_idx:
            switches += 1
        curr_idx = next_idx
        if active_penalty > 0.0:
            active_penalty *= post_schism_decay
            if active_penalty < 1e-6:
                active_penalty = 0.0

    return finish(switches, breaker_trips, cooldown_used,
                  regimes[curr_idx].id, active_penalty)


def maybe_record_ledger(db_path: Optional[str], payload: Dict[str, Any]) -> None:
    if not db_path:
        return
    rows = payload["runs"] if "runs" in payload else [payload]
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ledger_runs ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, seed INTEGER, "
            "switches INTEGER, final_regime TEXT, avg_payoffs_json TEXT)"
        )
        conn.executemany(
            "INSERT INTO ledger_runs "
            "(seed, switches, final_regime, avg_payoffs_json) "
            "VALUES (?, ?, ?, ?)",
            [(r["seed"], r["switches"], r["final_regime"],
              json.dumps(r["avg_payoffs"])) for r in rows],
        )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="BRK-04 simulation runner")
    parser.add_argument("--scenario-json", required=True)
    parser.add_argument("--db", default=None)
    parser.add_argument("--seed", type=int, default=20261218)
    parser.add_argument("--seeds", default=None)
    parser.add_argument("--rounds", type=int, default=200)
    parser.add_argument("--shock", default=None)
    parser.add_argument("--coalition-weight", type=float, default=0.25)
    parser.add_argument("--stay-weight", type=float, default=0.0)
    parser.add_argument("--breaker-toll-tax", type=float, default=-5.0)
    parser.add_argument("--no-breaker", action="store_true")
    parser.add_argument("--schism-cooldown", type=int, default=0)
    parser.add_argument("--legacy-penalty", type=float, default=2.0)
    parser.add_argument("--post-schism-decay", type=float, default=0.92)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.rounds < 1:
        parser.error("--rounds must be >= 1")

    scenario = json.loads(
        pathlib.Path(args.scenario_json).read_text(encoding="utf-8"))
    kwargs = dict(
        rounds=args.rounds, coalition_weight=args.coalition_weight,
        stay_weight=args.stay_weight, shock=args.shock,
        breaker_toll_tax=args.breaker_toll_tax, no_breaker=args.no_breaker,
        schism_cooldown=args.schism_cooldown,
        legacy_penalty=args.legacy_penalty,
        post_schism_decay=args.post_schism_decay,
    )
    if args.seeds:
        seed_list = [int(x.strip()) for x in args.seeds.split(",") if x.strip()]
        if not seed_list:
            parser.error("--seeds contained no seeds")
        runs = [simulate_run(scenario, seed=s, **kwargs) for s in seed_list]
        regimes = load_regimes(scenario)
        share_stats = {}
        for regime in regimes:
            vals = [r["shares"].get(regime.id, 0.0) for r in runs]
            mean = sum(vals) / len(vals)
            var = sum((v - mean) ** 2 for v in vals) / len(vals)
            share_stats[regime.id] = {
                "mean": mean, "variance": var, "std": var ** 0.5}
        payload: Dict[str, Any] = {
            "quorum_met": share_stats.get(ESCROW_ID, {}).get("mean", 0.0) >= 0.75,
            "mean_switches": sum(r["switches"] for r in runs) / len(runs),
            "share_stats": share_stats,
            "runs": runs,
        }
    else:
        payload = simulate_run(scenario, seed=args.seed, **kwargs)
    maybe_record_ledger(args.db, payload)
    print(json.dumps(payload, indent=2) if args.json else payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
