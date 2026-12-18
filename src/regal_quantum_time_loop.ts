/**
 * Regal quantum time loop — a cyclic clock on twelve court hours.
 *
 * A deterministic digital-physics model inspired by Deutsch CTC consistency.
 * Its results describe this simulation and do not establish physical temporal
 * displacement.
 *
 * The loop-hole is the empty center of the crown: a shift operator S on
 * a 12-site ring satisfies S^N = I, so the state returns to the throne
 * after one dynasty of ticks. A seed-dependent phase ω rides along, so
 *   U |k⟩ = e^{iω} |k+1 mod N⟩
 * and U^N = e^{i N ω} I. Fidelity is 1 by construction.
 *
 * The accumulated phase is global and unobservable on the clock alone. A
 * modeled stationary reference arm makes it relative and gives an interference
 * probability; this remains a mathematical observable, not a physical result.
 *
 * A separate 2-qubit Deutsch fixed-point toy is also computed; it is not
 * coupled to the clock, and its entropy-derived label does not describe the
 * clock or provide evidence of a physical CTC.
 */

export const LOOP_HOURS = 12;

export const COURT: readonly { name: string; oracle: string }[] = [
  { name: "Dawn Throne", oracle: "First light sits. The crown opens its eye." },
  { name: "Herald's Gate", oracle: "A voice names the hour. The court leans in." },
  { name: "Chancery", oracle: "Seals are pressed. What is written stays written." },
  { name: "Solar Court", oracle: "Gold noon. Every house is seen." },
  { name: "Pavilion", oracle: "Shade and silk. The will rests without leaving." },
  { name: "Meridian Crown", oracle: "The zenith. The hole in the ring is brightest here." },
  { name: "Vesper Hall", oracle: "Lamps are lit. The dynasty turns toward return." },
  { name: "Night Watch", oracle: "Only the faithful remain on the wall." },
  { name: "Vault", oracle: "What the loop keeps, it keeps. Nothing is extracted." },
  { name: "Mirror Gallery", oracle: "The crown looks into the crown." },
  { name: "Veil", oracle: "The last house before the throne remembers itself." },
  { name: "Return", oracle: "The state arrives as it left — phase and all." },
];

const SYLLABLES = ["aur", "el", "ix", "or", "vae", "lun", "rex", "sol", "nyx", "thal", "mir", "cor"];

export type C = [number, number];
export type Mat = C[][];

const cMul = (a: C, b: C): C => [a[0] * b[0] - a[1] * b[1], a[0] * b[1] + a[1] * b[0]];
const cAdd = (a: C, b: C): C => [a[0] + b[0], a[1] + b[1]];
const cScale = (a: C, s: number): C => [a[0] * s, a[1] * s];
const cAbs2 = (a: C) => a[0] * a[0] + a[1] * a[1];
const cExp = (theta: number): C => [Math.cos(theta), Math.sin(theta)];

export function hashSeed(s: string): number {
  let h = 2166136261 >>> 0;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function rng(seed: number) {
  let a = seed >>> 0;
  return () => {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function zeros(n: number): Mat {
  return Array.from({ length: n }, () => Array.from({ length: n }, () => [0, 0] as C));
}

function matMul(a: Mat, b: Mat): Mat {
  const n = a.length;
  const out = zeros(n);
  for (let i = 0; i < n; i++) {
    for (let k = 0; k < n; k++) {
      if (a[i][k][0] === 0 && a[i][k][1] === 0) continue;
      for (let j = 0; j < n; j++) {
        out[i][j] = cAdd(out[i][j], cMul(a[i][k], b[k][j]));
      }
    }
  }
  return out;
}

function dag(m: Mat): Mat {
  const n = m.length;
  const out = zeros(n);
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) {
      out[i][j] = [m[j][i][0], -m[j][i][1]];
    }
  }
  return out;
}

function kron2(a: Mat, b: Mat): Mat {
  const out = zeros(4);
  for (let i = 0; i < 2; i++) {
    for (let j = 0; j < 2; j++) {
      for (let k = 0; k < 2; k++) {
        for (let l = 0; l < 2; l++) {
          out[i * 2 + k][j * 2 + l] = cMul(a[i][j], b[k][l]);
        }
      }
    }
  }
  return out;
}

function ry(theta: number): Mat {
  const c = Math.cos(theta / 2);
  const s = Math.sin(theta / 2);
  return [
    [[c, 0], [-s, 0]],
    [[s, 0], [c, 0]],
  ];
}

function rz(phi: number): Mat {
  return [
    [cExp(-phi / 2), [0, 0]],
    [[0, 0], cExp(phi / 2)],
  ];
}

/** SWAP on two qubits — used to test the Deutsch map. */
export function swapGate(): Mat {
  const u = zeros(4);
  u[0][0] = [1, 0];
  u[1][2] = [1, 0];
  u[2][1] = [1, 0];
  u[3][3] = [1, 0];
  return u;
}

function cnot(): Mat {
  const u = zeros(4);
  u[0][0] = [1, 0];
  u[1][1] = [1, 0];
  u[2][3] = [1, 0];
  u[3][2] = [1, 0];
  return u;
}

function cz(): Mat {
  const u = zeros(4);
  u[0][0] = [1, 0];
  u[1][1] = [1, 0];
  u[2][2] = [1, 0];
  u[3][3] = [-1, 0];
  return u;
}

function ketBra(psi: C[]): Mat {
  const n = psi.length;
  const out = zeros(n);
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) {
      // |ψ⟩⟨ψ|_ij = ψ_i conj(ψ_j)
      out[i][j] = [
        psi[i][0] * psi[j][0] + psi[i][1] * psi[j][1],
        psi[i][1] * psi[j][0] - psi[i][0] * psi[j][1],
      ];
    }
  }
  return out;
}

function kronRho(cr: Mat, ctc: Mat): Mat {
  return kron2(cr, ctc);
}

function partialTraceCR(rho: Mat): Mat {
  // Systems: CR (bit 0, stride 2) ⊗ CTC (bit 1).
  const out: Mat = [
    [[0, 0], [0, 0]],
    [[0, 0], [0, 0]],
  ];
  for (let i = 0; i < 2; i++) {
    for (let j = 0; j < 2; j++) {
      out[i][j] = cAdd(rho[i][j], rho[2 + i][2 + j]);
    }
  }
  return out;
}

function frobenius(a: Mat, b: Mat): number {
  let s = 0;
  for (let i = 0; i < a.length; i++) {
    for (let j = 0; j < a.length; j++) {
      const d: C = [a[i][j][0] - b[i][j][0], a[i][j][1] - b[i][j][1]];
      s += cAbs2(d);
    }
  }
  return Math.sqrt(s);
}

function qubitEntropy(rho: Mat): number {
  const a = rho[0][0][0];
  const bx = rho[0][1][0];
  const by = rho[0][1][1];
  const r = Math.sqrt((a - 0.5) * (a - 0.5) + bx * bx + by * by);
  const l1 = Math.min(1, Math.max(0, 0.5 + r));
  const l2 = Math.min(1, Math.max(0, 0.5 - r));
  const term = (l: number) => (l < 1e-12 ? 0 : -l * Math.log2(l));
  return term(l1) + term(l2);
}

/** Pure qubit |ψ⟩⟨ψ| from Bloch angles — used by tests and the court mix. */
export function pureQubitRho(theta: number, phi: number): Mat {
  const psi: C[] = [
    [Math.cos(theta / 2), 0],
    cMul(cExp(phi), [Math.sin(theta / 2), 0]),
  ];
  return ketBra(psi);
}

export type DeutschPoint = {
  entropy: number;
  residual: number;
  iterations: number;
};

/** Deutsch CTC: ρ = Tr_CR[ U (ρ_CR ⊗ ρ) U† ]. */
export function deutschFixedPoint(U: Mat, rhoCR: Mat, steps = 48): DeutschPoint {
  if (!Number.isInteger(steps) || steps < 1) {
    throw new RangeError("Deutsch fixed-point steps must be a positive integer");
  }
  let rho: Mat = [
    [[0.5, 0], [0, 0]],
    [[0, 0], [0.5, 0]],
  ];
  const Ud = dag(U);
  let residual = 1;
  let it = 0;
  for (; it < steps; it++) {
    const full = matMul(matMul(U, kronRho(rhoCR, rho)), Ud);
    const next = partialTraceCR(full);
    residual = frobenius(next, rho);
    rho = next;
    if (residual < 1e-12) break;
  }
  return { entropy: qubitEntropy(rho), residual, iterations: it + 1 };
}

function normalize(v: C[]): C[] {
  let s = 0;
  for (const x of v) s += cAbs2(x);
  const n = Math.sqrt(s);
  if (n === 0) return v;
  return v.map((x) => cScale(x, 1 / n));
}

function braket(a: C[], b: C[]): C {
  let re = 0;
  let im = 0;
  for (let i = 0; i < a.length; i++) {
    re += a[i][0] * b[i][0] + a[i][1] * b[i][1];
    im += a[i][0] * b[i][1] - a[i][1] * b[i][0];
  }
  return [re, im];
}

/** Ideal two-path detection probability with finite coherence visibility. */
export function interferenceProbability(
  loopPhase: number,
  referencePhase: number,
  visibility = 1,
): number {
  if (!Number.isFinite(loopPhase) || !Number.isFinite(referencePhase)) {
    throw new RangeError("Interferometer phases must be finite");
  }
  if (!Number.isFinite(visibility) || visibility < 0 || visibility > 1) {
    throw new RangeError("Interferometer visibility must be between 0 and 1");
  }
  return Math.min(1, Math.max(0, 0.5 * (1 + visibility * Math.cos(loopPhase - referencePhase))));
}

function shift(psi: C[], omega: number): C[] {
  const N = psi.length;
  const phase = cExp(omega);
  const next: C[] = Array.from({ length: N }, () => [0, 0]);
  for (let k = 0; k < N; k++) {
    next[k] = cMul(phase, psi[(k - 1 + N) % N]);
  }
  return next;
}

export type LoopTick = {
  t: number;
  probs: number[];
  fidelity: number;
  phase: number;
  fringeVisibility: number;
  interferenceProbability: number;
};

export type RegalLoop = {
  seed: string;
  omega: number;
  sovereignHour: number;
  sovereignName: string;
  oracle: string;
  sigil: string;
  fidelityClose: number;
  globalPhase: number;
  referencePhase: number;
  interferometerCoherence: number;
  ticks: LoopTick[];
  deutsch: DeutschPoint;
  mixing: "sole dynasty" | "shared crown" | "a court of many pretenders";
};

export function computeRegalLoop(
  seedStr?: string,
  referencePhase = 0,
  interferometerCoherence = 1,
): RegalLoop {
  if (!Number.isFinite(referencePhase)) {
    throw new RangeError("Reference phase must be finite");
  }
  if (!Number.isFinite(interferometerCoherence) || interferometerCoherence < 0 || interferometerCoherence > 1) {
    throw new RangeError("Interferometer coherence must be between 0 and 1");
  }
  const seed = seedStr?.trim() || new Date().toISOString().slice(0, 10);
  const rand = rng(hashSeed(`regal-loop:${seed}`));
  const N = LOOP_HOURS;
  const omega = rand() * 2 * Math.PI;

  let psi: C[] = Array.from({ length: N }, () => {
    const w = 0.15 + rand();
    return cScale(cExp(rand() * 2 * Math.PI), Math.sqrt(w));
  });
  psi = normalize(psi);
  const psi0 = psi.map((x) => [x[0], x[1]] as C);

  const ticks: LoopTick[] = [];
  for (let t = 0; t <= N; t++) {
    const ov = braket(psi0, psi);
    const fidelity = Math.min(1, Math.sqrt(cAbs2(ov)));
    const phase = Math.atan2(ov[1], ov[0]);
    const fringeVisibility = fidelity * interferometerCoherence;
    ticks.push({
      t,
      probs: psi.map(cAbs2),
      fidelity,
      phase,
      fringeVisibility,
      interferenceProbability: interferenceProbability(phase, referencePhase, fringeVisibility),
    });
    if (t < N) psi = shift(psi, omega);
  }

  const close = ticks[N];
  let sovereignHour = 0;
  let best = -1;
  for (let i = 0; i < N; i++) {
    if (ticks[0].probs[i] > best) {
      best = ticks[0].probs[i];
      sovereignHour = i;
    }
  }
  const house = COURT[sovereignHour];

  const nSyl = 2 + Math.floor(rand() * 2);
  const sigil = Array.from({ length: nSyl }, () => SYLLABLES[Math.floor(rand() * SYLLABLES.length)])
    .join("")
    .toUpperCase();

  const rhoCR = pureQubitRho(rand() * Math.PI, rand() * 2 * Math.PI);
  const U = matMul(
    matMul(cz(), cnot()),
    kron2(ry(rand() * Math.PI), rz(rand() * 2 * Math.PI)),
  );
  const deutsch = deutschFixedPoint(U, rhoCR);

  const mixing: RegalLoop["mixing"] =
    deutsch.entropy < 0.35 ? "sole dynasty" : deutsch.entropy < 0.75 ? "shared crown" : "a court of many pretenders";

  const oracle = `${house.oracle} The loop-hole closes after ${N} hours: fidelity ${close.fidelity.toFixed(6)}. Separate toy-map label: ${mixing}.`;

  return {
    seed,
    omega,
    sovereignHour,
    sovereignName: house.name,
    oracle,
    sigil,
    fidelityClose: close.fidelity,
    globalPhase: close.phase,
    referencePhase,
    interferometerCoherence,
    ticks,
    deutsch,
    mixing,
  };
}