import { describe, expect, it } from 'vitest';
import {
  computeInternalAngleDegPx,
  computePixelMomentArmMetrics,
  projectPointOntoForceLinePx,
} from '../services/geometryMath';

describe('geometryMath (real pixel space 9:16 & diagonal directed_axis)', () => {
  const imgW = 720;
  const imgH = 1280;

  it('computes exact 90.0° orthogonal projection onto diagonal directed_axis in 720x1280 vertical image', () => {
    const loadPoint = { x: 600, y: 500 };
    const forceOrigin = { x: 200, y: 400 };
    const shoulder = { x: 450, y: 380 };

    const proj = projectPointOntoForceLinePx(shoulder, loadPoint, forceOrigin, imgW, imgH);
    const footPxX = (proj.footNorm1000.x / 1000) * imgW;
    const footPxY = (proj.footNorm1000.y / 1000) * imgH;
    const shPxX = (shoulder.x / 1000) * imgW;
    const shPxY = (shoulder.y / 1000) * imgH;
    const lpPxX = (loadPoint.x / 1000) * imgW;
    const lpPxY = (loadPoint.y / 1000) * imgH;
    const foPxX = (forceOrigin.x / 1000) * imgW;
    const foPxY = (forceOrigin.y / 1000) * imgH;

    // Dot product between (shoulder - foot) and (loadPoint - forceOrigin) in pixel space must be 0
    const ux = lpPxX - foPxX;
    const uy = lpPxY - foPxY;
    const vx = shPxX - footPxX;
    const vy = shPxY - footPxY;
    const cosTheta = (ux * vx + uy * vy) / (Math.hypot(ux, uy) * Math.hypot(vx, vy));
    const angleDeg = (Math.acos(Math.max(-1, Math.min(1, cosTheta))) * 180) / Math.PI;

    expect(Math.abs(angleDeg - 90)).toBeLessThanOrEqual(0.1);
    expect(proj.distancePx).toBeGreaterThan(0);
  });

  it('computes aspect-ratio-true internal angle in pixel space (90° right angle in 720x1280)', () => {
    // In 720x1280: 100 px right = 100/720*1000 = 138.89 norm X; 100 px down = 100/1280*1000 = 78.125 norm Y
    const vertex = { x: 500, y: 500 };
    const a = { x: 500 + (100 / imgW) * 1000, y: 500 };
    const b = { x: 500, y: 500 + (100 / imgH) * 1000 };

    const angle = computeInternalAngleDegPx(a, vertex, b, imgW, imgH);
    expect(Math.abs(angle - 90)).toBeLessThanOrEqual(0.1);
  });

  it('computes qualitative moment arm demand for upper-body row with diagonal force_origin', () => {
    const res = computePixelMomentArmMetrics({
      loadPoint: { x: 650, y: 520 },
      forceOrigin: { x: 250, y: 460 },
      primaryJoint: { x: 460, y: 380 }, // shoulder far from line
      secondaryJoint: { x: 560, y: 510 }, // elbow close to line
      exerciseFamily: 'pull',
      tensionMinimal: false,
      imgW,
      imgH,
    });

    expect(res.dPrimaryPx).toBeGreaterThan(res.dSecondaryPx);
    expect(res.qualitativeLabel).toContain('Demanda de Hombro:');
    expect(res.primaryFootNorm1000).not.toBeNull();
    expect(res.secondaryFootNorm1000).not.toBeNull();
  });

  it('computes exact perpendicular pixel distance for non-vertical chest_press machine directed_axis', () => {
    // Machine push line from (x1=200, y1=500) to (x2=800, y2=350) in 720x1280
    const loadPoint = { x: 800, y: 350 };
    const forceOrigin = { x: 200, y: 500 };
    const shoulder = { x: 350, y: 320 };
    const elbow = { x: 520, y: 490 };

    const res = computePixelMomentArmMetrics({
      loadPoint,
      forceOrigin,
      primaryJoint: shoulder,
      secondaryJoint: elbow,
      exerciseFamily: 'push',
      tensionMinimal: false,
      imgW,
      imgH,
    });

    const shProj = projectPointOntoForceLinePx(shoulder, loadPoint, forceOrigin, imgW, imgH);
    expect(res.dPrimaryPx).toBeCloseTo(shProj.distancePx, 2);
    expect(res.dPrimaryPx).toBeGreaterThan(50);
    expect(res.dSecondaryPx).toBeGreaterThan(10);
  });

  it('incline dumbbell press (gravity_vertical) in stretch never shows Tensión mecánica mínima when moment arm exists', () => {
    const res = computePixelMomentArmMetrics({
      loadPoint: { x: 480, y: 520 },
      forceOrigin: { x: 480, y: 1000 },
      forceMode: 'gravity_vertical',
      primaryJoint: { x: 350, y: 420 },
      secondaryJoint: { x: 560, y: 580 },
      exerciseFamily: 'push',
      tensionMinimal: true, // even if VLM erroneously flagged it
      isStretch: true,
      imgW,
      imgH,
    });

    expect(res.qualitativeLabel).not.toContain('Tensión mecánica mínima');
    expect(res.qualitativeLabel).toContain('Demanda de Hombro:');
    expect(res.dPrimaryPx).toBeGreaterThan(50);
  });
});
