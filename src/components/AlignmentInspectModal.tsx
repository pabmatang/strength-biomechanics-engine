import React, { useState, useEffect } from 'react';
import { X, Play, Eye, EyeOff } from 'lucide-react';
import type { AlignmentFrame, AlignmentAngleArc } from '../services/modalBiomechanicsClient';
import { formatAlignmentMetric, shouldDisplayAlignmentMetric } from '../utils/videoCompressor';

interface AlignmentInspectModalProps {
  frame: AlignmentFrame | null;
  cardTitle: string;
  exerciseType: string;
  cameraPlane?: string;
  isHipThrust?: boolean;
  onClose: () => void;
  onJumpToTimestamp: (tsSec: number) => void;
}

function buildArcSvgPath(
  a: [number, number],
  vertex: [number, number],
  b: [number, number],
  radius: number = 44
): { path: string; labelPos: [number, number] } {
  const angA = Math.atan2(a[1] - vertex[1], a[0] - vertex[0]);
  const angB = Math.atan2(b[1] - vertex[1], b[0] - vertex[0]);
  let diff = angB - angA;
  while (diff > Math.PI) diff -= 2 * Math.PI;
  while (diff < -Math.PI) diff += 2 * Math.PI;
  const sweepFlag = diff >= 0 ? 1 : 0;

  const startX = vertex[0] + radius * Math.cos(angA);
  const startY = vertex[1] + radius * Math.sin(angA);
  const endX = vertex[0] + radius * Math.cos(angB);
  const endY = vertex[1] + radius * Math.sin(angB);
  const midAng = angA + diff * 0.5;
  const labelPos: [number, number] = [
    Math.max(40, Math.min(960, vertex[0] + (radius + 26) * Math.cos(midAng))),
    Math.max(30, Math.min(970, vertex[1] + (radius + 26) * Math.sin(midAng))),
  ];

  const path = `M ${vertex[0]} ${vertex[1]} L ${startX.toFixed(1)} ${startY.toFixed(1)} A ${radius} ${radius} 0 0 ${sweepFlag} ${endX.toFixed(1)} ${endY.toFixed(1)} Z`;
  return { path, labelPos };
}

export const AlignmentInspectModal: React.FC<AlignmentInspectModalProps> = ({
  frame,
  cardTitle,
  exerciseType,
  cameraPlane,
  isHipThrust = false,
  onClose,
  onJumpToTimestamp,
}) => {
  const [showAngles, setShowAngles] = useState<boolean>(true);

  useEffect(() => {
    if (!frame) return;
    setShowAngles(true);
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [frame, onClose]);

  if (!frame) return null;

  const isUpperBodyInspect =
    /row|remo|t_bar|gironda|dorian|bench_press|incline_press|chest_press|lat_pulldown|pulldown|jal[oó]n|shoulder_press|overhead_press|bicep|tricep|curl|pushdown|dips|fondos|fly|p[aá]jaro|face_pull/i.test(
      exerciseType || ''
    );
  const isLowerBodyInspect =
    !isUpperBodyInspect &&
    /romanian_deadlift|deadlift|peso_muerto|rdl|hip_thrust|glute_bridge|squat|sentadilla|leg_press|prensa|leg_extension|leg_curl|curl_femoral|back_extension|glute|glute_kickback|cable_kickback|kickback|patada|lunge|zancada|hip_abduction|standing_abductor|seated_abductor|hip_adduction|adductor|abductor/i.test(
      exerciseType || ''
    );
  const rawOverlay = frame.joint_overlay || {};
  const imgW = frame.img_w ?? 1000;
  const imgH = frame.img_h ?? 1000;
  const baseUnit = Math.max(1, Math.min(imgW, imgH) / 500);
  const overlay: Record<string, [number, number]> = {};
  for (const [k, pt] of Object.entries(rawOverlay)) {
    if (!pt) continue;
    if (isUpperBodyInspect && (k === 'knee' || k === 'ankle')) continue;
    if (isLowerBodyInspect && (k === 'elbow' || k === 'wrist')) continue;
    overlay[k] = [(pt[0] / 1000) * imgW, (pt[1] / 1000) * imgH];
  }
  const arcs: AlignmentAngleArc[] = frame.angle_arcs || [];
  const badgeCls =
    frame.status === 'risk'
      ? 'bg-rose-500/20 text-rose-300 border-rose-500/40'
      : frame.status === 'caution'
      ? 'bg-amber-500/20 text-amber-300 border-amber-500/40'
      : 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40';
  const badgeLabel =
    frame.status === 'risk' ? 'Riesgo' : frame.status === 'caution' ? 'Precaución' : 'Óptima';

  const segments: Array<[string, string, string]> = isUpperBodyInspect
    ? [
        ['shoulder', 'hip', '#F59E0B'],
        ['shoulder', 'elbow', '#38BDF8'],
        ['elbow', 'wrist', '#38BDF8'],
      ]
    : isLowerBodyInspect
    ? [
        ['shoulder', 'hip', '#F59E0B'],
        ['hip', 'knee', '#38BDF8'],
        ['knee', 'ankle', '#38BDF8'],
      ]
    : [
        ['shoulder', 'hip', '#F59E0B'],
        ['hip', 'knee', '#38BDF8'],
        ['knee', 'ankle', '#38BDF8'],
        ['shoulder', 'elbow', '#38BDF8'],
        ['elbow', 'wrist', '#38BDF8'],
      ];

  const anklePt = overlay.ankle;

  return (
    <div
      data-testid="alignment-inspect-modal"
      className="fixed inset-0 z-[70] bg-black/85 backdrop-blur-md flex items-center justify-center p-3 sm:p-6"
      onClick={onClose}
    >
      <div
        className="w-full max-w-4xl bg-slate-950 border border-slate-800 rounded-3xl overflow-hidden shadow-2xl flex flex-col lg:flex-row max-h-[92vh]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Left: Large Photo + Precision SVG Angle Overlay */}
        <div className="relative flex-1 bg-black flex items-center justify-center min-h-[280px] sm:min-h-[380px] overflow-hidden">
          <div className="relative inline-block max-w-full max-h-[65vh]">
            {frame.snapshot_b64 && (
              <img
                src={`data:image/jpeg;base64,${frame.snapshot_b64}`}
                alt={cardTitle}
                className="block max-h-[65vh] w-auto max-w-full object-contain"
              />
            )}

            {frame.frame_valid !== false && showAngles && Object.keys(overlay).length > 0 && (
              <svg
                viewBox={`0 0 ${imgW} ${imgH}`}
                preserveAspectRatio="xMidYMid meet"
                className="absolute inset-0 w-full h-full pointer-events-none"
              >
              {/* Hip Thrust vertical shin reference line from ankle */}
              {isHipThrust && anklePt && (
                <line
                  x1={anklePt[0]}
                  y1={anklePt[1]}
                  x2={anklePt[0]}
                  y2={Math.max(baseUnit * 10, anklePt[1] - imgH * 0.26)}
                  stroke="#94A3B8"
                  strokeWidth={baseUnit * 1.3}
                  strokeDasharray={`${baseUnit * 4} ${baseUnit * 3}`}
                  strokeOpacity={0.7}
                />
              )}

              {/* Segment lines */}
              {segments.map(([fromK, toK, segColor]) => {
                const p1 = overlay[fromK];
                const p2 = overlay[toK];
                if (!p1 || !p2) return null;
                return (
                  <line
                    key={`${fromK}-${toK}`}
                    x1={p1[0]}
                    y1={p1[1]}
                    x2={p2[0]}
                    y2={p2[1]}
                    stroke={segColor}
                    strokeWidth={baseUnit * 1.8}
                    strokeLinecap="round"
                    strokeOpacity={0.85}
                  />
                );
              })}

              {/* Angle arcs & floating pills */}
              {arcs.filter((arc) => {
                if (isLowerBodyInspect && arc.id === 'elbow') {
                  return false;
                }
                if (arc.id === 'elbow' && arcs.some((o) => o.id === 'hip' || o.id === 'knee')) {
                  const vE = overlay[arc.vertex];
                  const vH = overlay.hip;
                  const vK = overlay.knee;
                  if (
                    vE &&
                    ((vH && Math.hypot(vE[0] - vH[0], vE[1] - vH[1]) < baseUnit * 45) ||
                      (vK && Math.hypot(vE[0] - vK[0], vE[1] - vK[1]) < baseUnit * 45))
                  ) {
                    return false;
                  }
                }
                return true;
              }).map((arc) => {
                const pA = overlay[arc.a];
                const pV = overlay[arc.vertex];
                const pB = overlay[arc.b];
                if (!pA || !pV || !pB) return null;
                const { path, labelPos } = buildArcSvgPath(pA, pV, pB, baseUnit * 22);
                const pillW = baseUnit * 42;
                const pillH = baseUnit * 18;
                return (
                  <g key={arc.id}>
                    <path
                      d={path}
                      fill={arc.color}
                      fillOpacity={0.16}
                      stroke={arc.color}
                      strokeWidth={baseUnit * 1.3}
                      strokeOpacity={0.75}
                    />
                    <rect
                      x={labelPos[0] - pillW / 2}
                      y={labelPos[1] - pillH / 2}
                      width={pillW}
                      height={pillH}
                      rx={baseUnit * 5}
                      fill="#020617"
                      fillOpacity={0.9}
                      stroke={arc.color}
                      strokeWidth={baseUnit * 1.2}
                    />
                    <text
                      x={labelPos[0]}
                      y={labelPos[1] + baseUnit * 4}
                      textAnchor="middle"
                      fill="#F8FAFC"
                      fontSize={baseUnit * 11.5}
                      fontWeight="700"
                      fontFamily="monospace"
                    >
                      {arc.degrees}°
                    </text>
                  </g>
                );
              })}

              {/* Joint vertices */}
              {Object.entries(overlay).map(([jKey, pt]) => (
                <circle
                  key={jKey}
                  data-joint={jKey}
                  cx={pt[0]}
                  cy={pt[1]}
                  r={baseUnit * 3.8}
                  fill="#F8FAFC"
                  stroke="#020617"
                  strokeWidth={baseUnit * 1.2}
                />
              ))}
              </svg>
            )}
          </div>

          {/* Top-left overlay toggle */}
          {frame.frame_valid !== false && (
            <button
              type="button"
              onClick={() => setShowAngles((prev) => !prev)}
              className="absolute top-3 left-3 px-2.5 py-1 rounded-xl bg-black/80 hover:bg-slate-900 border border-slate-700 text-[11px] font-bold text-slate-100 flex items-center gap-1.5 transition"
            >
              {showAngles ? <Eye className="w-3.5 h-3.5 text-cyan-400" /> : <EyeOff className="w-3.5 h-3.5 text-slate-400" />}
              <span>{showAngles ? 'Ver ángulos: ON' : 'Ver ángulos: OFF'}</span>
            </button>
          )}

          <div className="absolute top-3 right-3 flex items-center gap-1.5">
            {frame.frame_valid !== false && frame.agent_verified && (
              <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded-full border bg-cyan-500/20 text-cyan-200 border-cyan-500/40">
                Verificado por agente
              </span>
            )}
            <span
              className={`text-[11px] font-mono font-bold px-2.5 py-0.5 rounded-full border ${
                frame.frame_valid === false
                  ? 'bg-amber-500/20 text-amber-300 border-amber-500/40'
                  : badgeCls
              }`}
            >
              {frame.frame_valid === false ? 'Visibilidad limitada' : badgeLabel}
            </span>
          </div>
        </div>

        {/* Right / Bottom: Technical Phase Analysis */}
        <div className="w-full lg:w-80 p-4 sm:p-5 bg-slate-900/95 border-t lg:border-t-0 lg:border-l border-slate-800 flex flex-col justify-between gap-4 overflow-y-auto">
          <div className="space-y-3">
            <div className="flex items-start justify-between gap-2">
              <div>
                <span className="text-[10px] font-mono uppercase tracking-wider text-cyan-400 block">
                  Inspección Articular · {frame.timestamp_sec.toFixed(1)}s
                </span>
                <h3 className="text-sm font-black text-white">{cardTitle}</h3>
              </div>
              <button
                type="button"
                onClick={onClose}
                aria-label="Cerrar inspección"
                className="p-1.5 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-300"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {frame.frame_valid === false ? (
              <p className="text-[11px] text-amber-300/90 bg-amber-950/30 border border-amber-500/30 rounded-xl px-2.5 py-2">
                Sujeto no visible con nitidez en este fotograma; ángulos y líneas omitidos para evitar falsas lecturas.
              </p>
            ) : (
              (frame.metrics || frame.angles) && (
                <div className="flex flex-wrap gap-1.5">
                  {Object.entries(frame.metrics || frame.angles || {})
                    .filter(
                      ([mKey, mVal]) =>
                        mVal !== null &&
                        mVal !== undefined &&
                        !Number.isNaN(Number(mVal)) &&
                        shouldDisplayAlignmentMetric(mKey, exerciseType, cameraPlane)
                    )
                    .map(([mKey, mVal]) => {
                      const { label, formatted } = formatAlignmentMetric(mKey, Number(mVal));
                      const isPeakPhase =
                        frame.id === 'contraction' ||
                        /bloqueo|contracci[oó]n|lockout|peak/i.test(cardTitle || frame.phase_label || '');
                      const isHtKnee = isHipThrust && isPeakPhase && (mKey === 'knee_deg' || mKey === 'knee');
                      return (
                        <span
                          key={mKey}
                          className="text-[11px] font-mono px-2 py-1 rounded-lg bg-slate-950 border border-slate-700 text-cyan-300"
                        >
                          {label}: {formatted}
                          {isHtKnee ? ' · Óptimo 85°–95°' : ''}
                        </span>
                      );
                    })}
                </div>
              )
            )}

            <div className="p-2.5 rounded-xl bg-slate-950/80 border border-slate-800 flex items-center justify-between text-[11px]">
              <span className="text-slate-400 font-medium">Alineación articular</span>
              <span
                className={`font-bold ${
                  frame.frame_valid === false
                    ? 'text-amber-300'
                    : frame.status === 'risk'
                    ? 'text-rose-300'
                    : frame.status === 'caution'
                    ? 'text-amber-300'
                    : 'text-emerald-300'
                }`}
              >
                {frame.frame_valid === false
                  ? 'No evaluable'
                  : frame.status === 'risk'
                  ? 'Desalineación detectada · Corregir'
                  : frame.status === 'caution'
                  ? 'Alineación mejorable'
                  : 'Bien alineado'}
              </span>
            </div>

            {frame.frame_valid !== false && (
              <div className="p-3 rounded-2xl bg-slate-950/90 border border-slate-800 space-y-1.5">
                <span className="text-[10px] font-mono uppercase tracking-wider text-slate-400 block">
                  Diagnóstico biomecánico
                </span>
                {frame.clinical_note ? (
                  <p className="text-xs text-slate-200 leading-relaxed">{frame.clinical_note}</p>
                ) : (
                  (frame.notes || []).map((note, idx) => (
                    <p key={idx} className="text-xs text-slate-200 leading-relaxed">
                      • {note}
                    </p>
                  ))
                )}
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={() => {
              onJumpToTimestamp(frame.timestamp_sec);
              onClose();
            }}
            className="w-full py-2.5 px-4 rounded-xl bg-gradient-to-r from-cyan-600 to-blue-600 hover:from-cyan-500 hover:to-blue-500 text-white text-xs font-black flex items-center justify-center gap-2 shadow-lg shadow-cyan-600/25 transition"
          >
            <Play className="w-3.5 h-3.5 fill-current" />
            <span>Ir a este instante en el vídeo ({frame.timestamp_sec.toFixed(1)}s)</span>
          </button>
        </div>
      </div>
    </div>
  );
};
