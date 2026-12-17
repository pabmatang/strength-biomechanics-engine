/**
 * Pure TypeScript port of MIA's Schmitt Trigger Rep Counter & Scientific VBT Engine.
 * Zero DOM dependencies — 100% deterministic and unit-testable.
 */

import type { RepetitionSummary, TimelineCue } from './modalBiomechanicsClient';

export interface JointPoint2D {
  x: number;
  y: number;
  score: number;
}

export interface PoseLandmarkFrame {
  timeSec: number;
  personPresent: boolean;
  lockedSide: 'left' | 'right';
  joints: {
    shoulder: JointPoint2D;
    elbow: JointPoint2D;
    wrist: JointPoint2D;
    hip: JointPoint2D;
    knee: JointPoint2D;
    ankle: JointPoint2D;
    ear?: JointPoint2D;
  };
  allJoints?: Record<string, JointPoint2D>;
  bbox?: { minX: number; minY: number; maxX: number; maxY: number };
}

export type ExerciseFamily =
  | 'push'
  | 'pull'
  | 'hip_hinge'
  | 'hip_thrust'
  | 'glute_kickback'
  | 'squat'
  | 'isolation_elbow'
  | 'isolation_knee';

export function resolveExerciseFamily(exerciseType: string, exerciseName: string = ''): ExerciseFamily {
  const ex = `${exerciseType} ${exerciseName}`.toLowerCase();
  if (/glute_kickback|cable_kickback|kickback|patada|extensi[oó]n de cadera en polea/.test(ex)) return 'glute_kickback';
  if (/hip_thrust|hip thrust|glute_bridge|puente/.test(ex)) return 'hip_thrust';
  if (/romanian_deadlift|deadlift|peso muerto|rdl|back_extension|hiperextensi/.test(ex)) return 'hip_hinge';
  if (/squat|sentadilla|leg_press|prensa|hack|bulgarian|lunge|zancada/.test(ex)) return 'squat';
  if (/leg_extension|leg_curl|curl_femoral|extensi[oó]n_de_cu/.test(ex)) return 'isolation_knee';
  if (/biceps_curl|curl_biceps|triceps_pushdown|triceps_extension|curl|extensi[oó]n_tr/.test(ex)) return 'isolation_elbow';
  if (/row|remo|t_bar|pulldown|jal[oó]n|pullup|dominada|face_pull/.test(ex)) return 'pull';
  return 'push';
}

export function computeAngleDeg(a: JointPoint2D, v: JointPoint2D, b: JointPoint2D): number {
  const ux = a.x - v.x;
  const uy = a.y - v.y;
  const vx = b.x - v.x;
  const vy = b.y - v.y;
  const nu = Math.hypot(ux, uy);
  const nv = Math.hypot(vx, vy);
  if (nu < 1e-6 || nv < 1e-6) return 180;
  const cosVal = Math.max(-1, Math.min(1, (ux * vx + uy * vy) / (nu * nv)));
  return Math.max(0, Math.min(180, (Math.acos(cosVal) * 180) / Math.PI));
}

export function medianFilter1d(arr: number[], kernelSize: number): number[] {
  const n = arr.length;
  if (n < 3 || kernelSize < 3) return [...arr];
  const k = kernelSize % 2 === 0 ? kernelSize + 1 : kernelSize;
  const half = Math.floor(k / 2);
  const out = new Array<number>(n);
  for (let i = 0; i < n; i++) {
    const win: number[] = [];
    for (let j = Math.max(0, i - half); j <= Math.min(n - 1, i + half); j++) {
      win.push(arr[j]);
    }
    win.sort((a, b) => a - b);
    out[i] = win[Math.floor(win.length / 2)];
  }
  return out;
}

export function smoothSignal1d(arr: number[], fps: number, personPresent?: boolean[]): number[] {
  const n = arr.length;
  if (n < 5) return [...arr];
  const work = [...arr];

  if (personPresent && personPresent.length === n) {
    const validIdxs: number[] = [];
    for (let i = 0; i < n; i++) {
      if (personPresent[i]) validIdxs.push(i);
    }
    if (validIdxs.length >= 5) {
      for (let i = 0; i < n; i++) {
        if (!personPresent[i]) {
          // Linear interpolation between nearest valid neighbors
          let prevI = validIdxs[0];
          let nextI = validIdxs[validIdxs.length - 1];
          for (let k = 0; k < validIdxs.length; k++) {
            if (validIdxs[k] < i) prevI = validIdxs[k];
            if (validIdxs[k] > i) {
              nextI = validIdxs[k];
              break;
            }
          }
          if (prevI === nextI || i <= prevI) work[i] = arr[prevI];
          else if (i >= nextI) work[i] = arr[nextI];
          else {
            const alpha = (i - prevI) / (nextI - prevI);
            work[i] = arr[prevI] * (1 - alpha) + arr[nextI] * alpha;
          }
        }
      }
    }
  }

  const medWin = Math.max(3, Math.round(0.30 * fps));
  const med = medianFilter1d(work, medWin);

  // Light triangular moving average (~0.40s) for zero-phase smoothing
  const maWin = Math.max(3, Math.round(0.40 * fps));
  const half = Math.floor(maWin / 2);
  const out = new Array<number>(n);
  for (let i = 0; i < n; i++) {
    let sum = 0;
    let wSum = 0;
    for (let j = Math.max(0, i - half); j <= Math.min(n - 1, i + half); j++) {
      const w = half + 1 - Math.abs(j - i);
      sum += med[j] * w;
      wSum += w;
    }
    out[i] = wSum > 0 ? sum / wSum : med[i];
  }
  return out;
}

function percentile(sorted: number[], p: number): number {
  if (sorted.length === 0) return 0;
  const idx = (p / 100) * (sorted.length - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  if (lo === hi) return sorted[lo];
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (idx - lo);
}

export interface DetectedRepWindow {
  startIdx: number;
  valleyIdx: number;
  peakIdx: number;
  startSec: number;
  valleySec: number;
  endSec: number;
  amp: number;
}

export function detectRepsSchmittTrigger(
  smoothed: number[],
  timestamps: number[],
  fps: number,
  personPresent: boolean[],
  minAmpFloor: number = 0.025,
  thresholds?: { lowThresh?: number; highThresh?: number }
): { reps: DetectedRepWindow[]; peakTimesSec: number[]; valleyTimesSec: number[]; normScale: number } {
  const n = smoothed.length;
  if (n < 7 || timestamps.length !== n) {
    return { reps: [], peakTimesSec: [], valleyTimesSec: [], normScale: 0 };
  }

  const activeVals: number[] = [];
  for (let i = 0; i < n; i++) {
    if (personPresent[i]) activeVals.push(smoothed[i]);
  }
  if (activeVals.length < 7) {
    return { reps: [], peakTimesSec: [], valleyTimesSec: [], normScale: 0 };
  }

  const sortedActive = [...activeVals].sort((a, b) => a - b);
  const p5 = percentile(sortedActive, 5);
  const p95 = percentile(sortedActive, 95);
  const normScale = Math.max(0, p95 - p5);
  if (normScale < minAmpFloor) {
    return { reps: [], peakTimesSec: [], valleyTimesSec: [], normScale };
  }

  const normSeg = smoothed.map((v) => Math.max(0, Math.min(1.5, (v - p5) / Math.max(1e-6, normScale))));

  const LOW_THRESH = thresholds?.lowThresh ?? 0.35;
  const HIGH_THRESH = thresholds?.highThresh ?? 0.65;

  type Extremum = { idx: number; kind: 'peak' | 'valley'; val: number };
  const extrema: Extremum[] = [];
  let state: 'LOW' | 'HIGH' | null = null;
  let lowMinI = 0;
  let lowMinV = Infinity;
  let highMaxI = 0;
  let highMaxV = -Infinity;

  const initN = Math.min(5, normSeg.length);
  const initSorted = [...normSeg.slice(0, initN)].sort((a, b) => a - b);
  const initVal = initSorted[Math.floor(initSorted.length / 2)];
  if (initVal >= 0.55) {
    state = 'HIGH';
    highMaxI = 0;
    highMaxV = normSeg[0];
    for (let i = 1; i < initN; i++) {
      if (normSeg[i] > highMaxV) {
        highMaxV = normSeg[i];
        highMaxI = i;
      }
    }
  } else if (initVal <= 0.45) {
    state = 'LOW';
    lowMinI = 0;
    lowMinV = normSeg[0];
    for (let i = 1; i < initN; i++) {
      if (normSeg[i] < lowMinV) {
        lowMinV = normSeg[i];
        lowMinI = i;
      }
    }
  }

  for (let i = 0; i < normSeg.length; i++) {
    const v = normSeg[i];
    if (state === null) {
      if (v < LOW_THRESH) {
        state = 'LOW';
        lowMinI = i;
        lowMinV = v;
      } else if (v > HIGH_THRESH) {
        state = 'HIGH';
        highMaxI = i;
        highMaxV = v;
      }
      continue;
    }

    if (state === 'HIGH') {
      if (v > highMaxV) {
        highMaxV = v;
        highMaxI = i;
      }
      if (v < LOW_THRESH) {
        extrema.push({ idx: highMaxI, kind: 'peak', val: smoothed[highMaxI] });
        state = 'LOW';
        lowMinI = i;
        lowMinV = v;
      }
    } else if (state === 'LOW') {
      if (v < lowMinV) {
        lowMinV = v;
        lowMinI = i;
      }
      if (v > HIGH_THRESH) {
        extrema.push({ idx: lowMinI, kind: 'valley', val: smoothed[lowMinI] });
        state = 'HIGH';
        highMaxI = i;
        highMaxV = v;
      }
    }
  }

  if (state === 'HIGH' && extrema.some((e) => e.kind === 'valley')) {
    extrema.push({ idx: highMaxI, kind: 'peak', val: smoothed[highMaxI] });
  } else if (state === 'LOW' && extrema.some((e) => e.kind === 'peak')) {
    extrema.push({ idx: lowMinI, kind: 'valley', val: smoothed[lowMinI] });
  }

  const t0 = timestamps[0] || 0;
  const reps: DetectedRepWindow[] = [];

  for (let k = 0; k < extrema.length - 1; k++) {
    if (extrema[k].kind === 'valley' && extrema[k + 1].kind === 'peak') {
      const vf = extrema[k].idx;
      const pf = extrema[k + 1].idx;
      const amp = smoothed[pf] - smoothed[vf];
      const concDur = timestamps[pf] - timestamps[vf];
      if (amp < 0.18 * normScale) continue;
      if (concDur < 0.25 || concDur > 7.5) continue;

      const hasPrevPeak = k >= 1 && extrema[k - 1].kind === 'peak';
      let sf = hasPrevPeak ? extrema[k - 1].idx : 0;

      if (!hasPrevPeak) {
        let preMax = smoothed[0];
        for (let f = 0; f <= vf; f++) {
          if (smoothed[f] > preMax) preMax = smoothed[f];
        }
        if (preMax - smoothed[vf] >= 0.18 * normScale) {
          for (let f = 0; f < vf; f++) {
            if (preMax - smoothed[f] >= 0.10 * (preMax - smoothed[vf])) {
              sf = Math.max(0, f - 1);
              break;
            }
          }
        } else {
          sf = vf;
        }
      }

      // Trim idle standing time before actual descent (< 0.85 of drop span)
      if (sf < vf) {
        const dropSpan = smoothed[sf] - smoothed[vf];
        if (dropSpan > 1e-6) {
          const onsetThresh = smoothed[vf] + 0.85 * dropSpan;
          for (let f = vf - 1; f >= sf; f--) {
            if (smoothed[f] >= onsetThresh) {
              sf = f;
              break;
            }
          }
        }
      }

      if (timestamps[vf] - timestamps[sf] > 5.0) {
        sf = Math.max(sf, vf - Math.round(4.5 * fps));
      }

      const totalCycleDur = pf > sf ? timestamps[pf] - timestamps[sf] : timestamps[pf] - timestamps[vf];
      if (hasPrevPeak && totalCycleDur < 0.85) continue;

      reps.push({
        startIdx: sf,
        valleyIdx: vf,
        peakIdx: pf,
        startSec: Number(Math.max(0, timestamps[sf] - t0).toFixed(3)),
        valleySec: Number(Math.max(0, timestamps[vf] - t0).toFixed(3)),
        endSec: Number(Math.max(0, timestamps[pf] - t0).toFixed(3)),
        amp,
      });
    }
  }

  return {
    reps,
    peakTimesSec: extrema.filter((e) => e.kind === 'peak').map((e) => Number((timestamps[e.idx] - t0).toFixed(1))),
    valleyTimesSec: extrema.filter((e) => e.kind === 'valley').map((e) => Number((timestamps[e.idx] - t0).toFixed(1))),
    normScale,
  };
}

export function mapVelocityLossToRir(
  velLossPct: number,
  totalReps: number = 6,
  perceivedRir?: number | null,
  hasProgressiveDrop: boolean = true
): {
  exactRir: number;
  exactRpe: number;
  rirStr: string;
  proximity: 'safe' | 'effective_growth' | 'absolute_failure' | 'submaximal';
  verdict: string;
} {
  // Block 1 guard: never assign RIR 0 / RPE 10.0 on short/edited clips (<= 5 reps) with <= 5% velocity loss
  // or without a clear progressive drop at the end of the set.
  if (velLossPct <= 5 && (totalReps <= 5 || !hasProgressiveDrop)) {
    const alignedRir =
      perceivedRir !== null && perceivedRir !== undefined && !Number.isNaN(perceivedRir)
        ? Math.max(1, Math.min(4, Math.round(perceivedRir)))
        : 2;
    return {
      exactRir: alignedRir,
      exactRpe: Number((10 - alignedRir).toFixed(1)),
      rirStr: alignedRir >= 4 ? '4+' : String(alignedRir),
      proximity: alignedRir <= 2 ? 'effective_growth' : 'safe',
      verdict:
        perceivedRir !== null && perceivedRir !== undefined
          ? `Clip corto sin pérdida significativa de velocidad (${velLossPct}%): RIR alineado con tu check-in (RIR ${alignedRir}).`
          : `Clip corto sin caída progresiva de velocidad (${velLossPct}%): RIR conservador estimado (${alignedRir}).`,
    };
  }

  if (velLossPct >= 45 && totalReps >= 3 && hasProgressiveDrop) {
    return {
      exactRir: 0,
      exactRpe: 10.0,
      rirStr: '0',
      proximity: 'absolute_failure',
      verdict: 'Fallo muscular técnico alcanzado (pérdida de velocidad >= 45%).',
    };
  }
  if (velLossPct >= 32) {
    return {
      exactRir: 1,
      exactRpe: 9.0,
      rirStr: '1',
      proximity: 'effective_growth',
      verdict: 'Serie muy exigente cerca del fallo (RIR 1), máximo estímulo mecánico.',
    };
  }
  if (velLossPct >= 20) {
    return {
      exactRir: 2,
      exactRpe: 8.0,
      rirStr: '2',
      proximity: 'effective_growth',
      verdict: 'Zona óptima de hipertrofia (RIR 2) con alta tensión mecánica y fatiga controlada.',
    };
  }
  if (velLossPct >= 10) {
    return {
      exactRir: 3,
      exactRpe: 7.0,
      rirStr: '3',
      proximity: 'safe',
      verdict: 'Estímulo sólido con margen técnico (RIR 3).',
    };
  }
  return {
    exactRir: 4,
    exactRpe: 6.0,
    rirStr: '4+',
    proximity: 'submaximal',
    verdict: 'Serie submáxima o conservadora (RIR 4+); margen amplio en recámara.',
  };
}

export interface LocalKinematicsResult {
  family: ExerciseFamily;
  fps: number;
  durationSec: number;
  personPresentPct: number;
  totalReps: number;
  repetitionsSummary: RepetitionSummary[];
  repVelocitiesPct: number[];
  velocityLossPct: number;
  avgTempoStr: string;
  estimatedRir: string;
  exactRir: number;
  exactRpe: number;
  failureProximity: 'safe' | 'effective_growth' | 'absolute_failure' | 'submaximal';
  coachVerdict: string;
  keyMoments: TimelineCue[];
  primarySignalSmoothed: number[];
  hipYVec: number[];
  elbowAngles: number[];
  hipAngles: number[];
  kneeAngles: number[];
}

export function computeLocalKinematicsAndVbt(
  frames: PoseLandmarkFrame[],
  exerciseType: string,
  exerciseName: string = '',
  perceivedRir?: number | null
): LocalKinematicsResult {
  const n = frames.length;
  const family = resolveExerciseFamily(exerciseType, exerciseName);
  const timestamps = frames.map((f) => f.timeSec);
  const t0 = timestamps[0] ?? 0;
  const durationSec = n > 1 ? Math.max(0.1, timestamps[n - 1] - t0) : 0;
  const fps = n > 1 ? (n - 1) / durationSec : 15;
  const personPresent = frames.map((f) =>
    family === 'hip_thrust'
      ? f.personPresent || ((f.joints.hip.score ?? 0) >= 0.25 && (f.joints.shoulder.score ?? 0) >= 0.25)
      : f.personPresent
  );
  const presentCount = personPresent.filter(Boolean).length;
  const personPresentPct = n > 0 ? Math.round((presentCount / n) * 1000) / 10 : 0;

  const hipYVec = frames.map((f) => f.joints.hip.y);
  const elbowAngles = frames.map((f) => computeAngleDeg(f.joints.shoulder, f.joints.elbow, f.joints.wrist));
  let hipAngles = frames.map((f) => computeAngleDeg(f.joints.shoulder, f.joints.hip, f.joints.knee));
  let kneeAngles = frames.map((f) => computeAngleDeg(f.joints.hip, f.joints.knee, f.joints.ankle));

  let rawSignal: number[];
  let customMinAmpFloor = 0.025;
  let customThresholds: { lowThresh?: number; highThresh?: number } | undefined;
  if (family === 'glute_kickback') {
    const hasLeft = frames.some((f) => f.allJoints?.left_ankle && f.allJoints?.left_hip);
    const hasRight = frames.some((f) => f.allJoints?.right_ankle && f.allJoints?.right_hip);
    const validIdxs = frames
      .map((f, i) => (f.personPresent ? i : -1))
      .filter((i) => i >= 0);
    const pool = validIdxs.length >= 2 ? validIdxs : frames.map((_, i) => i);

    let activeSide: 'left' | 'right' | 'locked' = 'locked';
    if (hasLeft && hasRight) {
      const rangeFor = (side: 'left' | 'right') => {
        let minDx = Infinity;
        let maxDx = -Infinity;
        for (const i of pool) {
          const ak = frames[i].allJoints?.[`${side}_ankle`];
          const hp = frames[i].allJoints?.[`${side}_hip`];
          if (!ak || !hp) continue;
          const dx = ak.x - hp.x;
          if (dx < minDx) minDx = dx;
          if (dx > maxDx) maxDx = dx;
        }
        return Number.isFinite(minDx) && Number.isFinite(maxDx) ? maxDx - minDx : 0;
      };
      activeSide = rangeFor('left') >= rangeFor('right') ? 'left' : 'right';
    }

    const getLegPt = (f: PoseLandmarkFrame, key: 'shoulder' | 'hip' | 'knee' | 'ankle') => {
      if (activeSide !== 'locked') {
        const pt = f.allJoints?.[`${activeSide}_${key}`];
        if (pt) return pt;
      }
      return f.joints[key];
    };

    hipAngles = frames.map((f) =>
      computeAngleDeg(getLegPt(f, 'shoulder'), getLegPt(f, 'hip'), getLegPt(f, 'knee'))
    );
    kneeAngles = frames.map((f) =>
      computeAngleDeg(getLegPt(f, 'hip'), getLegPt(f, 'knee'), getLegPt(f, 'ankle'))
    );

    const dxArr = frames.map((f) => getLegPt(f, 'ankle').x - getLegPt(f, 'hip').x);
    const torsoDxSamples = pool
      .map((i) => getLegPt(frames[i], 'shoulder').x - getLegPt(frames[i], 'hip').x)
      .sort((a, b) => a - b);
    const medianTorsoDx =
      torsoDxSamples.length > 0 ? torsoDxSamples[Math.floor(torsoDxSamples.length / 2)] : 0;

    // Facing right (shoulder ahead of hip): kicking back moves ankle left (-x), so peak contraction = -(ankle.x - hip.x).
    // Facing left (shoulder behind hip): kicking back moves ankle right (+x), so peak contraction = +(ankle.x - hip.x).
    let sign = medianTorsoDx >= 0 ? -1 : 1;
    if (Math.abs(medianTorsoDx) < 0.02) {
      // Upright torso fallback: correlate with hip angle (extension = larger angle)
      const meanDx = dxArr.reduce((s, v) => s + v, 0) / Math.max(1, dxArr.length);
      const meanAng = hipAngles.reduce((s, v) => s + v, 0) / Math.max(1, hipAngles.length);
      let cov = 0;
      for (let i = 0; i < n; i++) {
        cov += (dxArr[i] - meanDx) * (hipAngles[i] - meanAng);
      }
      sign = cov >= 0 ? 1 : -1;
    }
    rawSignal = dxArr.map((dx) => dx * sign);
  } else if (family === 'hip_hinge') {
    const shY = frames.map((f) => f.joints.shoulder.y);
    const akY = frames.map((f) => f.joints.ankle.y);
    let minShIdx = 0;
    for (let i = 1; i < n; i++) {
      if (shY[i] < shY[minShIdx]) minShIdx = i;
    }
    const standH = Math.max(0.20, akY[minShIdx] - shY[minShIdx]);
    rawSignal = shY.map((y) => -(y / standH));
  } else if (family === 'hip_thrust') {
    const torsoLens: number[] = [];
    const bboxHeights: number[] = [];
    const activeHipYs: number[] = [];
    const activeHipAngs: number[] = [];
    for (let i = 0; i < n; i++) {
      if (!personPresent[i]) continue;
      const f = frames[i];
      const tl = Math.hypot(f.joints.shoulder.x - f.joints.hip.x, f.joints.shoulder.y - f.joints.hip.y);
      if (tl > 0.04) torsoLens.push(tl);
      if (f.bbox) {
        const bh = f.bbox.maxY - f.bbox.minY;
        if (bh > 0.05) bboxHeights.push(bh);
      }
      activeHipYs.push(hipYVec[i]);
      activeHipAngs.push(hipAngles[i]);
    }
    torsoLens.sort((a, b) => a - b);
    bboxHeights.sort((a, b) => a - b);
    const medTorso = torsoLens.length > 0 ? torsoLens[Math.floor(torsoLens.length / 2)] : 0;
    const medBBox = bboxHeights.length > 0 ? bboxHeights[Math.floor(bboxHeights.length / 2)] : 0;
    const bodyScale = Math.max(0.08, medTorso || (medBBox > 0 ? 0.5 * medBBox : 0.20));

    const deltaHipY =
      activeHipYs.length >= 2 ? Math.max(...activeHipYs) - Math.min(...activeHipYs) : 0;
    const deltaHipAngle =
      activeHipAngs.length >= 2 ? Math.max(...activeHipAngs) - Math.min(...activeHipAngs) : 0;
    const meetsPhysicalFloor = deltaHipY >= 0.14 * bodyScale || deltaHipAngle >= 18;

    rawSignal = frames.map(
      (_, i) => 0.65 * -(hipYVec[i] / bodyScale) + 0.35 * (hipAngles[i] / 60.0)
    );
    customMinAmpFloor = meetsPhysicalFloor ? 0.04 : 999;
    customThresholds = { lowThresh: 0.30, highThresh: 0.65 };
  } else if (family === 'squat') {
    rawSignal = hipYVec.map((y) => -y);
  } else if (family === 'pull' || family === 'isolation_elbow') {
    // Contraction (smaller elbow angle) = peak
    rawSignal = elbowAngles.map((deg) => -deg / 180.0);
  } else if (family === 'isolation_knee') {
    const isCurl = /curl/i.test(`${exerciseType} ${exerciseName}`);
    rawSignal = kneeAngles.map((deg) => (isCurl ? -deg / 180.0 : deg / 180.0));
  } else {
    // Push: wrist elevation relative to shoulder
    rawSignal = frames.map((f) => -(f.joints.wrist.y - f.joints.shoulder.y));
  }

  let smoothed = smoothSignal1d(rawSignal, fps, personPresent);
  let { reps } = detectRepsSchmittTrigger(
    smoothed,
    timestamps,
    fps,
    personPresent,
    customMinAmpFloor,
    customThresholds
  );
  if (family === 'hip_thrust') {
    reps = reps.filter((r) => {
      const dur = r.endSec - r.startSec;
      return dur >= 0.8 && dur <= 8.0;
    });
  }

  // Horizontal seated presses (e.g. Hammer Strength Bench Press) move forward rather than vertically;
  // fall back to elbow extension angle when vertical wrist-shoulder signal finds < 2 reps.
  if (family === 'push' && reps.length < 2) {
    const elbowSig = elbowAngles.map((deg) => deg / 180.0);
    const elbowSmoothed = smoothSignal1d(elbowSig, fps, personPresent);
    const elbowRes = detectRepsSchmittTrigger(elbowSmoothed, timestamps, fps, personPresent);
    if (elbowRes.reps.length > reps.length) {
      smoothed = elbowSmoothed;
      reps = elbowRes.reps;
    }
  } else if (family === 'glute_kickback' && reps.length < 2) {
    const hipSig = hipAngles.map((deg) => deg / 180.0);
    const hipSmoothed = smoothSignal1d(hipSig, fps, personPresent);
    const hipRes = detectRepsSchmittTrigger(hipSmoothed, timestamps, fps, personPresent);
    if (hipRes.reps.length > reps.length) {
      smoothed = hipSmoothed;
      reps = hipRes.reps;
    }
  }

  if (reps.length === 0) {
    const rirInfo = mapVelocityLossToRir(0);
    return {
      family,
      fps,
      durationSec,
      personPresentPct,
      totalReps: 0,
      repetitionsSummary: [],
      repVelocitiesPct: [],
      velocityLossPct: 0,
      avgTempoStr: '0.0s-0.0s-0.0s',
      estimatedRir: rirInfo.rirStr,
      exactRir: rirInfo.exactRir,
      exactRpe: rirInfo.exactRpe,
      failureProximity: rirInfo.proximity,
      coachVerdict: rirInfo.verdict,
      keyMoments: [],
      primarySignalSmoothed: smoothed,
      hipYVec,
      elbowAngles,
      hipAngles,
      kneeAngles,
    };
  }

  const roms = reps.map((r) => Math.max(1e-4, r.amp));
  const sortedRoms = [...roms].sort((a, b) => a - b);
  const medianRom = Math.max(1e-4, percentile(sortedRoms, 50));

  const rawVNorms = reps.map((r, i) => {
    const concS = Math.max(0.35, r.endSec - r.valleySec);
    return (roms[i] / medianRom) / concS;
  });

  // Winsorize late noise spikes (i >= 3 > 1.30 * earlyMedian)
  const earlySlice = rawVNorms.slice(0, Math.min(3, rawVNorms.length)).sort((a, b) => a - b);
  const earlyMed = Math.max(1e-6, earlySlice[Math.floor(earlySlice.length / 2)] || 1);
  const vNorms = rawVNorms.map((vn, i) => (i >= 3 ? Math.min(vn, 1.30 * earlyMed) : vn));

  const N = vNorms.length;
  const vBest = N >= 3 ? Math.max(vNorms[0], vNorms[1]) : vNorms[0];
  let vEnd = vNorms[N - 1];
  if (N >= 4) {
    vEnd = Math.min(vNorms[N - 1], vNorms[N - 2]);
  }
  const velLossPct = N >= 2 ? Math.round(Math.max(0, Math.min(70, (1 - vEnd / Math.max(1e-6, vBest)) * 100))) : 0;
  const repVelocitiesPct = vNorms.map((vn) => Math.round((1000 * vn) / Math.max(1e-6, vBest)) / 10);

  const primaryAngleArr =
    family === 'pull' || family === 'push' || family === 'isolation_elbow'
      ? elbowAngles
      : family === 'isolation_knee' || family === 'squat'
      ? kneeAngles
      : hipAngles;

  const repetitionsSummary: RepetitionSummary[] = reps.map((r, idx) => {
    const ecc = Math.max(0.2, Number((r.valleySec - r.startSec).toFixed(2)));
    const conc = Math.max(0.25, Number((r.endSec - r.valleySec).toFixed(2)));
    const pause = 0.2;
    const minAng = Math.min(...primaryAngleArr.slice(r.startIdx, r.peakIdx + 1));
    const maxAng = Math.max(...primaryAngleArr.slice(r.startIdx, r.peakIdx + 1));
    return {
      rep_number: idx + 1,
      rep_index: idx + 1,
      start_time: Number(r.startSec.toFixed(2)),
      start_sec: r.startSec,
      valley_sec: r.valleySec,
      inflection_time: Number(r.valleySec.toFixed(2)),
      inflection_sec: r.valleySec,
      end_time: Number(r.endSec.toFixed(2)),
      end_sec: r.endSec,
      peak_sec: r.endSec,
      eccentric_sec: ecc,
      pause_sec: pause,
      concentric_sec: conc,
      eccentric_time_s: ecc,
      pause_time_s: pause,
      concentric_time_s: conc,
      rel_vel_pct: repVelocitiesPct[idx],
      min_primary_angle: Math.round(minAng),
      max_primary_angle: Math.round(maxAng),
      rom_deg: Math.round(maxAng - minAng),
      rom_pct_of_rep1: Math.round((roms[idx] / medianRom) * 1000) / 10,
      mean_concentric_vel: repVelocitiesPct[idx],
      verdict: {
        status: 'OPTIMAL',
        dominant_joint: family === 'hip_hinge' || family === 'hip_thrust' || family === 'glute_kickback' ? 'Cadera' : family === 'squat' || family === 'isolation_knee' ? 'Rodilla' : 'Codo',
        target_alignment: true,
        primary_torque_bias: family === 'hip_hinge' || family === 'hip_thrust' || family === 'glute_kickback' ? 'hip' : 'knee',
        inflection_knee_deg: Math.round(kneeAngles[r.valleyIdx] ?? 160),
        inflection_hip_deg: Math.round(hipAngles[r.valleyIdx] ?? 75),
        d_hip_norm: 0.7,
        d_knee_norm: 0.3,
        d_shoulder_norm: 0.5,
        recommendation: '',
      },
    };
  });

  const meanEcc = (repetitionsSummary.reduce((s, r) => s + r.eccentric_sec, 0) / N).toFixed(1);
  const meanPau = (repetitionsSummary.reduce((s, r) => s + r.pause_sec, 0) / N).toFixed(1);
  const meanCon = (repetitionsSummary.reduce((s, r) => s + r.concentric_sec, 0) / N).toFixed(1);
  const avgTempoStr = `${meanEcc}s-${meanPau}s-${meanCon}s`;

  const hasProgressiveDrop =
    N >= 3 && vNorms[N - 1] <= vBest * 0.85 && (vNorms[N - 1] <= vNorms[0] * 0.9 || vNorms[N - 2] <= vBest * 0.9);
  const rirInfo = mapVelocityLossToRir(velLossPct, N, perceivedRir, hasProgressiveDrop);

  // Max 3 Key Moments: Best Rep (argmax vNorm), Hardest Point, Final Rep
  let bestIdx = 0;
  let worstIdx = 0;
  for (let i = 1; i < N; i++) {
    if (vNorms[i] > vNorms[bestIdx]) bestIdx = i;
    if (vNorms[i] < vNorms[worstIdx]) worstIdx = i;
  }

  const keyMoments: TimelineCue[] = [
    {
      rep_index: bestIdx + 1,
      timestamp_sec: Number(((reps[bestIdx].valleySec + reps[bestIdx].endSec) * 0.5).toFixed(2)),
      type: 'positive',
      badge: 'Mejor Rep',
      message: `Rep #${bestIdx + 1} alcanzó la máxima velocidad concéntrica (${repVelocitiesPct[bestIdx]}%).`,
      technical_fix: 'Mantén esa intención de empuje/tracción desde el inicio.',
      affected_joint: family === 'hip_hinge' || family === 'hip_thrust' || family === 'glute_kickback' ? 'hip' : 'elbow',
    },
  ];
  if (N >= 2 && worstIdx !== bestIdx) {
    keyMoments.push({
      rep_index: worstIdx + 1,
      timestamp_sec: Number(((reps[worstIdx].valleySec + reps[worstIdx].endSec) * 0.5).toFixed(2)),
      type: velLossPct >= 30 ? 'warning' : 'positive',
      badge: 'Punto Más Duro',
      message: `Rep #${worstIdx + 1} registró la mayor frenada concéntrica (${repVelocitiesPct[worstIdx]}%).`,
      technical_fix: 'Sostén el bracing y la trayectoria estable en la zona crítica.',
      affected_joint: family === 'hip_hinge' || family === 'hip_thrust' || family === 'glute_kickback' ? 'hip' : 'knee',
    });
  }
  if (N >= 2) {
    keyMoments.push({
      rep_index: N,
      timestamp_sec: Number(reps[N - 1].endSec.toFixed(2)),
      type: rirInfo.exactRir <= 1 ? 'warning' : 'positive',
      badge: 'Rep Final',
      message: `Cierre de serie en Rep #${N} · Pérdida de velocidad ${velLossPct}% (RIR ${rirInfo.rirStr}).`,
      technical_fix: 'Controla el último descenso antes de soltar la carga.',
      affected_joint: 'hip',
    });
  }

  return {
    family,
    fps,
    durationSec,
    personPresentPct,
    totalReps: N,
    repetitionsSummary,
    repVelocitiesPct,
    velocityLossPct: velLossPct,
    avgTempoStr,
    estimatedRir: rirInfo.rirStr,
    exactRir: rirInfo.exactRir,
    exactRpe: rirInfo.exactRpe,
    failureProximity: rirInfo.proximity,
    coachVerdict: rirInfo.verdict,
    keyMoments: keyMoments.slice(0, 3),
    primarySignalSmoothed: smoothed,
    hipYVec,
    elbowAngles,
    hipAngles,
    kneeAngles,
  };
}
