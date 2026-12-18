import assert from "assert";
import {
  computeRegalLoop,
  deutschFixedPoint,
  interferenceProbability,
  LOOP_HOURS,
  pureQubitRho,
  swapGate,
} from "../src/regal_quantum_time_loop";

const loop = computeRegalLoop("crown-seed");
assert.deepStrictEqual(loop, computeRegalLoop("crown-seed"));
assert.strictEqual(loop.ticks.length, LOOP_HOURS + 1);
assert.ok(Math.abs(loop.fidelityClose - 1) < 1e-12);

const expectedPhase = LOOP_HOURS * loop.omega;
const phaseError = Math.atan2(
  Math.sin(loop.globalPhase - expectedPhase),
  Math.cos(loop.globalPhase - expectedPhase),
);
assert.ok(Math.abs(phaseError) < 1e-12);

const referencePhase = 0.37;
const interferometer = computeRegalLoop("crown-seed", referencePhase);
assert.strictEqual(interferometer.omega, loop.omega);
assert.strictEqual(interferometer.fidelityClose, loop.fidelityClose);
assert.strictEqual(interferometer.referencePhase, referencePhase);
assert.ok(
  Math.abs(
    interferometer.ticks[LOOP_HOURS].interferenceProbability -
      0.5 * (1 + Math.cos(expectedPhase - referencePhase)),
  ) < 1e-12,
);
assert.ok(
  Math.abs(interferometer.ticks[0].interferenceProbability - 0.5 * (1 + Math.cos(referencePhase))) <
    1e-12,
);
assert.throws(() => computeRegalLoop("crown-seed", Number.NaN), RangeError);

const coherence = 0.4;
const reducedCoherence = computeRegalLoop("crown-seed", referencePhase, coherence);
assert.strictEqual(reducedCoherence.interferometerCoherence, coherence);
assert.ok(Math.abs(reducedCoherence.ticks[LOOP_HOURS].fringeVisibility - coherence) < 1e-12);
assert.ok(
  Math.abs(
    reducedCoherence.ticks[LOOP_HOURS].interferenceProbability -
      0.5 * (1 + coherence * Math.cos(expectedPhase - referencePhase)),
  ) < 1e-12,
);
assert.strictEqual(
  computeRegalLoop("crown-seed", referencePhase, 0).ticks[LOOP_HOURS].interferenceProbability,
  0.5,
);
assert.throws(() => computeRegalLoop("crown-seed", referencePhase, 1.01), RangeError);
assert.throws(() => interferenceProbability(0, 0, Number.NaN), RangeError);

const commonPhaseShift = 1.23;
assert.ok(
  Math.abs(
    interferenceProbability(expectedPhase + commonPhaseShift, referencePhase + commonPhaseShift) -
      interferenceProbability(expectedPhase, referencePhase),
  ) < 1e-12,
);
const fringe = Array.from({ length: 16 }, (_, i) =>
  interferenceProbability(expectedPhase, (2 * Math.PI * i) / 16, coherence),
);
assert.strictEqual(fringe.length, 16);
assert.ok(fringe.every((probability) => probability >= 0.5 * (1 - coherence) - 1e-12));
assert.ok(fringe.every((probability) => probability <= 0.5 * (1 + coherence) + 1e-12));
const fringeMaximum = interferenceProbability(expectedPhase, expectedPhase, coherence);
const fringeMinimum = interferenceProbability(expectedPhase, expectedPhase + Math.PI, coherence);
assert.ok(Math.abs(fringeMaximum - fringeMinimum - coherence) < 1e-12);

for (const tick of loop.ticks) {
  assert.ok(Math.abs(tick.probs.reduce((sum, probability) => sum + probability, 0) - 1) < 1e-12);
  assert.ok(tick.fidelity >= 0 && tick.fidelity <= 1 + 1e-12);
  assert.ok(tick.fringeVisibility >= 0 && tick.fringeVisibility <= 1);
  assert.ok(tick.interferenceProbability >= 0 && tick.interferenceProbability <= 1);
}

const fixedPoint = deutschFixedPoint(swapGate(), pureQubitRho(0.7, 1.3));
assert.ok(fixedPoint.residual < 1e-12);
assert.ok(fixedPoint.entropy < 1e-12);
assert.throws(
  () => deutschFixedPoint(swapGate(), pureQubitRho(0.7, 1.3), 0),
  RangeError,
);

console.log("Regal quantum time-loop checks passed.");