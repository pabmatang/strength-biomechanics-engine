import { describe, expect, it } from 'vitest';
import {
  computeLocalKinematicsAndVbt,
  mapVelocityLossToRir,
  type PoseLandmarkFrame,
} from '../services/localRepCounter';

function makeRdlFrame(timeSec: number, shoulderY: number, opts?: { hipOccluded?: boolean }): PoseLandmarkFrame {
  return {
    timeSec,
    personPresent: true,
    lockedSide: 'right',
    joints: {
      shoulder: { x: 0.48, y: shoulderY, score: 0.95 },
      elbow: { x: 0.47, y: shoulderY + 0.14, score: 0.9 },
      wrist: { x: 0.46, y: shoulderY + 0.28, score: 0.9 },
      hip: { x: 0.56, y: opts?.hipOccluded ? 0.52 : 0.48, score: opts?.hipOccluded ? 0.2 : 0.9 },
      knee: { x: 0.52, y: 0.68, score: 0.88 },
      ankle: { x: 0.52, y: 0.88, score: 0.92 },
    },
  };
}

function makeHipThrustFrame(timeSec: number, hipY: number): PoseLandmarkFrame {
  return {
    timeSec,
    personPresent: true,
    lockedSide: 'right',
    joints: {
      shoulder: { x: 0.36, y: 0.42, score: 0.92 },
      elbow: { x: 0.38, y: 0.48, score: 0.85 },
      wrist: { x: 0.42, y: 0.52, score: 0.85 },
      hip: { x: 0.52, y: hipY, score: 0.95 },
      knee: { x: 0.68, y: 0.44, score: 0.95 },
      ankle: { x: 0.69, y: 0.68, score: 0.92 },
    },
  };
}

describe('localRepCounter (Schmitt Trigger + Scientific VBT)', () => {
  it('detects all 8 reps on RDL starting standing (frame 0 HIGH) with occlusion ripples', () => {
    const fps = 15;
    const frames: PoseLandmarkFrame[] = [];
    // 8 reps: each 3.6s (1.8s down + 1.8s up), starting standing (shoulderY = 0.25 -> 0.46 -> 0.25)
    // Plus slight slowing on last 2 reps for realistic VBT
    const repDurations = [3.2, 3.2, 3.2, 3.4, 3.4, 3.6, 4.0, 4.4];
    let t = 0;

    // 0.3s standing before Rep #1 starts
    for (let k = 0; k < 5; k++) {
      frames.push(makeRdlFrame(t, 0.25));
      t += 1 / fps;
    }

    for (let r = 0; r < repDurations.length; r++) {
      const dur = repDurations[r];
      const nSteps = Math.round(dur * fps);
      for (let s = 0; s < nSteps; s++) {
        const phase = s / nSteps; // 0..1
        // cosine wave: 0 -> 1 -> 0 (down then up)
        const depth = 0.5 * (1 - Math.cos(2 * Math.PI * phase));
        // inject tiny 1-frame plate occlusion ripple near bottom
        const ripple = Math.abs(phase - 0.5) < 0.05 && s % 2 === 0 ? 0.012 : 0;
        const shY = 0.25 + depth * 0.22 + ripple;
        frames.push(makeRdlFrame(t, shY, { hipOccluded: depth > 0.7 }));
        t += 1 / fps;
      }
    }

    const res = computeLocalKinematicsAndVbt(frames, 'romanian_deadlift', 'Peso Muerto Rumano');
    expect(res.family).toBe('hip_hinge');
    expect(res.totalReps).toBe(8);
    expect(res.repetitionsSummary).toHaveLength(8);
    expect(res.repetitionsSummary[0].eccentric_sec).toBeLessThan(3.5);
    expect(res.velocityLossPct).toBeGreaterThan(0);
    expect(res.keyMoments.length).toBeLessThanOrEqual(3);
  });

  it('winsorizes a noisy fast Rep #6 so v_best stays on Rep #1/#2 (no false RIR 0)', () => {
    const fps = 15;
    const frames: PoseLandmarkFrame[] = [];
    // Reps 1..5 steady ~2.4s each; Rep #6 has a sudden short concentric spike (0.6s); Rep #7 steady ~2.6s
    const concDurs = [1.2, 1.25, 1.3, 1.35, 1.4, 0.55, 1.45];
    let t = 0;

    for (let r = 0; r < concDurs.length; r++) {
      const eccDur = 1.4;
      const conDur = concDurs[r];
      const nEcc = Math.round(eccDur * fps);
      const nCon = Math.round(conDur * fps);
      for (let i = 0; i < nEcc; i++) {
        const p = i / nEcc;
        frames.push(makeRdlFrame(t, 0.25 + 0.22 * p));
        t += 1 / fps;
      }
      for (let i = 0; i < nCon; i++) {
        const p = i / nCon;
        frames.push(makeRdlFrame(t, 0.47 - 0.22 * p));
        t += 1 / fps;
      }
    }

    const res = computeLocalKinematicsAndVbt(frames, 'romanian_deadlift', 'Peso Muerto Rumano');
    expect(res.totalReps).toBe(7);
    // Without winsorizing Rep #6, loss would be 1 - (1/1.45)/(1/0.55) = 62% (RIR 0).
    // With winsorizing Rep #6 to early median (~1.25s), loss vs Rep #1 (~1.2s) is ~17% (RIR >= 2).
    expect(res.velocityLossPct).toBeLessThan(35);
    expect(res.exactRir).toBeGreaterThanOrEqual(2);
  });

  it('counts 7 reps cleanly on Hip Thrust', () => {
    const fps = 15;
    const frames: PoseLandmarkFrame[] = [];
    let t = 0;
    // Start at bottom (hipY = 0.62 -> up to 0.40 -> back to 0.62)
    for (let r = 0; r < 7; r++) {
      const nHalf = Math.round(1.1 * fps);
      for (let i = 0; i < nHalf; i++) {
        const p = i / nHalf;
        frames.push(makeHipThrustFrame(t, 0.62 - 0.22 * p));
        t += 1 / fps;
      }
      for (let i = 0; i < nHalf; i++) {
        const p = i / nHalf;
        frames.push(makeHipThrustFrame(t, 0.40 + 0.22 * p));
        t += 1 / fps;
      }
    }

    const res = computeLocalKinematicsAndVbt(frames, 'hip_thrust', 'Hip Thrust');
    expect(res.family).toBe('hip_thrust');
    expect(res.totalReps).toBe(7);
  });

  it('never assigns RIR 0 on short clip (<= 5 reps) with 0% velocity loss and aligns with check-in RIR 1-2', () => {
    const withCheckIn = mapVelocityLossToRir(0, 4, 2, false);
    expect(withCheckIn.exactRir).toBe(2);
    expect(withCheckIn.exactRpe).toBe(8.0);
    expect(withCheckIn.rirStr).toBe('2');

    const withoutCheckIn = mapVelocityLossToRir(0, 3, null, false);
    expect(withoutCheckIn.exactRir).toBeGreaterThan(0);
    expect(withoutCheckIn.exactRpe).toBeLessThan(10.0);
  });

  it('counts glute_kickback reps using active leg horizontal displacement even with static torso and arms', () => {
    const fps = 15;
    const frames: PoseLandmarkFrame[] = [];
    let t = 0;

    // Facing right (shoulder.x > hip.x), arms and torso completely static,
    // left leg is stance leg (static), right leg kicks backward (-x) and returns forward (+x).
    for (let r = 0; r < 4; r++) {
      const nHalf = Math.round(1.0 * fps);
      for (let i = 0; i < nHalf; i++) {
        const p = i / nHalf; // 0 (stretch forward) -> 1 (kick back)
        const rightAnkleX = 0.56 - 0.32 * p;
        const rightKneeX = 0.52 - 0.22 * p;
        frames.push({
          timeSec: t,
          personPresent: true,
          lockedSide: 'left', // Intentionally locked on stance side to verify active-leg selection!
          joints: {
            shoulder: { x: 0.58, y: 0.30, score: 0.95 },
            elbow: { x: 0.64, y: 0.40, score: 0.95 },
            wrist: { x: 0.70, y: 0.42, score: 0.95 },
            hip: { x: 0.46, y: 0.50, score: 0.95 },
            knee: { x: 0.46, y: 0.70, score: 0.95 },
            ankle: { x: 0.46, y: 0.90, score: 0.95 },
          },
          allJoints: {
            left_shoulder: { x: 0.58, y: 0.30, score: 0.95 },
            left_hip: { x: 0.46, y: 0.50, score: 0.95 },
            left_knee: { x: 0.46, y: 0.70, score: 0.95 },
            left_ankle: { x: 0.46, y: 0.90, score: 0.95 },
            right_shoulder: { x: 0.58, y: 0.30, score: 0.95 },
            right_hip: { x: 0.46, y: 0.50, score: 0.95 },
            right_knee: { x: rightKneeX, y: 0.68, score: 0.95 },
            right_ankle: { x: rightAnkleX, y: 0.78, score: 0.95 },
          },
        });
        t += 1 / fps;
      }
      for (let i = 0; i < nHalf; i++) {
        const p = i / nHalf; // 0 (kick back) -> 1 (stretch forward)
        const rightAnkleX = 0.24 + 0.32 * p;
        const rightKneeX = 0.30 + 0.22 * p;
        frames.push({
          timeSec: t,
          personPresent: true,
          lockedSide: 'left',
          joints: {
            shoulder: { x: 0.58, y: 0.30, score: 0.95 },
            elbow: { x: 0.64, y: 0.40, score: 0.95 },
            wrist: { x: 0.70, y: 0.42, score: 0.95 },
            hip: { x: 0.46, y: 0.50, score: 0.95 },
            knee: { x: 0.46, y: 0.70, score: 0.95 },
            ankle: { x: 0.46, y: 0.90, score: 0.95 },
          },
          allJoints: {
            left_shoulder: { x: 0.58, y: 0.30, score: 0.95 },
            left_hip: { x: 0.46, y: 0.50, score: 0.95 },
            left_knee: { x: 0.46, y: 0.70, score: 0.95 },
            left_ankle: { x: 0.46, y: 0.90, score: 0.95 },
            right_shoulder: { x: 0.58, y: 0.30, score: 0.95 },
            right_hip: { x: 0.46, y: 0.50, score: 0.95 },
            right_knee: { x: rightKneeX, y: 0.68, score: 0.95 },
            right_ankle: { x: rightAnkleX, y: 0.78, score: 0.95 },
          },
        });
        t += 1 / fps;
      }
    }

    const res = computeLocalKinematicsAndVbt(frames, 'cable_kickback', 'Patada de Glúteo en Polea');
    expect(res.family).toBe('glute_kickback');
    expect(res.totalReps).toBe(4);
    expect(res.repetitionsSummary[0].verdict.dominant_joint).toBe('Cadera');
  });

  it('counts 8 reps on 9:16 Hip Thrust with small 0.055 Δhip_y and 0.30 hip visibility (belt occlusion)', () => {
    const fps = 15;
    const frames: PoseLandmarkFrame[] = [];
    let t = 0;

    // 9:16 portrait video: horizontal torso length ~ 0.19 (bodyScale ~ 0.19),
    // hip_y oscillates only 0.055 (0.585 -> 0.530 -> 0.585) ~ 0.29 * bodyScale,
    // hip score = 0.30 (belt occlusion), femur tilts opening hip angle from ~115° to ~168°.
    for (let r = 0; r < 8; r++) {
      const nHalf = Math.round(0.9 * fps);
      for (let i = 0; i < nHalf; i++) {
        const p = i / nHalf;
        const hipY = 0.585 - 0.055 * p;
        const kneeY = 0.54 - 0.01 * p;
        frames.push({
          timeSec: t,
          personPresent: true,
          lockedSide: 'right',
          bbox: { minX: 0.20, minY: 0.35, maxX: 0.85, maxY: 0.72 },
          joints: {
            shoulder: { x: 0.30, y: 0.50, score: 0.90 },
            elbow: { x: 0.34, y: 0.55, score: 0.85 },
            wrist: { x: 0.40, y: 0.55, score: 0.85 },
            hip: { x: 0.48, y: hipY, score: 0.30 },
            knee: { x: 0.68, y: kneeY, score: 0.92 },
            ankle: { x: 0.70, y: 0.70, score: 0.92 },
          },
        });
        t += 1 / fps;
      }
      for (let i = 0; i < nHalf; i++) {
        const p = i / nHalf;
        const hipY = 0.530 + 0.055 * p;
        const kneeY = 0.53 + 0.01 * p;
        frames.push({
          timeSec: t,
          personPresent: true,
          lockedSide: 'right',
          bbox: { minX: 0.20, minY: 0.35, maxX: 0.85, maxY: 0.72 },
          joints: {
            shoulder: { x: 0.30, y: 0.50, score: 0.90 },
            elbow: { x: 0.34, y: 0.55, score: 0.85 },
            wrist: { x: 0.40, y: 0.55, score: 0.85 },
            hip: { x: 0.48, y: hipY, score: 0.30 },
            knee: { x: 0.68, y: kneeY, score: 0.92 },
            ankle: { x: 0.70, y: 0.70, score: 0.92 },
          },
        });
        t += 1 / fps;
      }
    }

    const res = computeLocalKinematicsAndVbt(frames, 'machine_hip_thrust', 'Hip Thrust en Máquina');
    expect(res.family).toBe('hip_thrust');
    expect(res.totalReps).toBe(8);
  });
});
