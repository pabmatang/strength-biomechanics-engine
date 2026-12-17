/**
 * Exact Pixel-Space Biomechanical Geometry (Block 4):
 * Converts normalized [0..1000] / [0..1] coordinates into real image pixels (imgW x imgH)
 * BEFORE computing orthogonal projections, right-angle moment arms, and joint angles,
 * eliminating 9:16 vertical aspect-ratio distortion.
 */

export interface NormPoint1000 {
  x: number;
  y: number;
}

export interface PixelProjectionResult {
  jointPx: { x: number; y: number };
  footPx: { x: number; y: number };
  footNorm1000: NormPoint1000;
  distancePx: number;
}

export function computeInternalAngleDegPx(
  aNorm1000: NormPoint1000,
  vertexNorm1000: NormPoint1000,
  bNorm1000: NormPoint1000,
  imgW: number,
  imgH: number
): number {
  const ax = (aNorm1000.x / 1000) * imgW;
  const ay = (aNorm1000.y / 1000) * imgH;
  const vx = (vertexNorm1000.x / 1000) * imgW;
  const vy = (vertexNorm1000.y / 1000) * imgH;
  const bx = (bNorm1000.x / 1000) * imgW;
  const by = (bNorm1000.y / 1000) * imgH;

  const uX = ax - vx;
  const uY = ay - vy;
  const vX = bx - vx;
  const vY = by - vy;
  const nu = Math.hypot(uX, uY);
  const nv = Math.hypot(vX, vY);
  if (nu < 1e-4 || nv < 1e-4) return 180;

  const cosVal = Math.max(-1, Math.min(1, (uX * vX + uY * vY) / (nu * nv)));
  return Math.max(0, Math.min(180, Number(((Math.acos(cosVal) * 180) / Math.PI).toFixed(1))));
}

export function projectPointOntoForceLinePx(
  jointNorm1000: NormPoint1000,
  loadNorm1000: NormPoint1000,
  forceOriginNorm1000: NormPoint1000 | null | undefined,
  imgW: number,
  imgH: number
): PixelProjectionResult {
  const jx = (jointNorm1000.x / 1000) * imgW;
  const jy = (jointNorm1000.y / 1000) * imgH;
  const lx = (loadNorm1000.x / 1000) * imgW;
  const ly = (loadNorm1000.y / 1000) * imgH;
  let fx = forceOriginNorm1000 ? (forceOriginNorm1000.x / 1000) * imgW : lx;
  let fy = forceOriginNorm1000 ? (forceOriginNorm1000.y / 1000) * imgH : ly + imgH * 0.25;

  let dx = fx - lx;
  let dy = fy - ly;
  let len2 = dx * dx + dy * dy;
  if (len2 < 1) {
    // Fallback to vertical gravity downward
    fx = lx;
    fy = ly + imgH * 0.25;
    dx = 0;
    dy = imgH * 0.25;
    len2 = dy * dy;
  }

  const t = ((jx - lx) * dx + (jy - ly) * dy) / len2;
  const footX = lx + t * dx;
  const footY = ly + t * dy;
  const distancePx = Math.hypot(jx - footX, jy - footY);

  return {
    jointPx: { x: jx, y: jy },
    footPx: { x: footX, y: footY },
    footNorm1000: {
      x: Number(((footX / Math.max(1, imgW)) * 1000).toFixed(2)),
      y: Number(((footY / Math.max(1, imgH)) * 1000).toFixed(2)),
    },
    distancePx,
  };
}

export function computePixelMomentArmMetrics(params: {
  loadPoint: NormPoint1000;
  forceOrigin?: NormPoint1000 | null;
  forceMode?: 'gravity_vertical' | 'directed_axis' | 'axial_pad';
  primaryJoint: NormPoint1000 | null;
  secondaryJoint: NormPoint1000 | null;
  exerciseFamily: string;
  tensionMinimal: boolean;
  isStretch?: boolean;
  imgW: number;
  imgH: number;
}): {
  primaryFootNorm1000: NormPoint1000 | null;
  secondaryFootNorm1000: NormPoint1000 | null;
  dPrimaryPx: number;
  dSecondaryPx: number;
  primaryPct: number;
  secondaryPct: number;
  qualitativeLabel: string;
} {
  const {
    loadPoint,
    forceOrigin,
    forceMode,
    primaryJoint,
    secondaryJoint,
    exerciseFamily,
    tensionMinimal,
    isStretch,
    imgW,
    imgH,
  } = params;

  const effectiveOrigin = forceMode === 'gravity_vertical' ? null : forceOrigin;

  const proj1 = primaryJoint
    ? projectPointOntoForceLinePx(primaryJoint, loadPoint, effectiveOrigin, imgW, imgH)
    : null;
  const proj2 = secondaryJoint
    ? projectPointOntoForceLinePx(secondaryJoint, loadPoint, effectiveOrigin, imgW, imgH)
    : null;

  const d1 = proj1?.distancePx ?? 0;
  const d2 = proj2?.distancePx ?? 0;

  const minEffectiveArmPx = Math.max(10, imgW * 0.025);
  const hasRealStretchArm = Boolean(isStretch && (d1 >= minEffectiveArmPx || d2 >= minEffectiveArmPx));

  if (tensionMinimal && !hasRealStretchArm) {
    return {
      primaryFootNorm1000: proj1?.footNorm1000 ?? null,
      secondaryFootNorm1000: proj2?.footNorm1000 ?? null,
      dPrimaryPx: d1,
      dSecondaryPx: d2,
      primaryPct: 50,
      secondaryPct: 50,
      qualitativeLabel: 'Carga alineada sobre el eje · Tensión mecánica mínima',
    };
  }

  const isUpper =
    exerciseFamily === 'push' ||
    exerciseFamily === 'pull' ||
    exerciseFamily === 'isolation_elbow';

  const eps = Math.max(12, imgW * 0.03);
  const ratio = d1 + d2 > 0 ? (d1 + eps) / (d1 + d2 + 2 * eps) : 0.65;
  const p1 = Math.round(ratio * 100);
  const p2 = 100 - p1;

  const j1Name = isUpper
    ? 'Hombro'
    : exerciseFamily === 'squat'
    ? 'Rodilla'
    : exerciseFamily === 'glute_kickback'
    ? 'Cadera / Glúteo'
    : 'Cadera';
  const j2Name = isUpper ? 'Codo' : exerciseFamily === 'squat' ? 'Cadera' : 'Rodilla';

  let qualitativeLabel: string;
  if (exerciseFamily === 'isolation_elbow') {
    qualitativeLabel =
      ratio <= 0.42
        ? 'Demanda de Codo (Bíceps): Muy Alta · Estabilización de Hombro: Baja'
        : ratio <= 0.58
        ? 'Demanda de Codo (Bíceps): Alta · Estabilización de Hombro: Moderada'
        : 'Demanda de Codo (Bíceps): Alta · Estabilización de Hombro: Controlada';
  } else if (ratio >= 0.72) {
    qualitativeLabel = `Demanda de ${j1Name}: Muy Alta · Demanda de ${j2Name}: Baja`;
  } else if (ratio >= 0.58) {
    qualitativeLabel = `Demanda de ${j1Name}: Alta · Demanda de ${j2Name}: Moderada`;
  } else if (ratio >= 0.42) {
    qualitativeLabel = `Demanda de ${j1Name}: Equilibrada · Demanda de ${j2Name}: Equilibrada`;
  } else {
    qualitativeLabel = `Demanda de ${j1Name}: Moderada · Demanda de ${j2Name}: Alta`;
  }

  return {
    primaryFootNorm1000: proj1?.footNorm1000 ?? null,
    secondaryFootNorm1000: proj2?.footNorm1000 ?? null,
    dPrimaryPx: d1,
    dSecondaryPx: d2,
    primaryPct: p1,
    secondaryPct: p2,
    qualitativeLabel,
  };
}
