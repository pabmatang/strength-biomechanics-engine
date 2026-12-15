import { describe, it, expect } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  RecordingGuideCard,
  InsufficientQualityCard,
  RECORDING_GUIDE_STORAGE_KEY,
  readGuideDismissed,
  writeGuideDismissed,
} from '../components/RecordingGuideCard';
import {
  computeSlidingTrimWindow,
  clampPlayerTimeToTrim,
  extractRotationFromMp4Matrix,
  computeRotatedOutputDimensions,
  computeRelativePlayerClock,
  formatAlignmentMetric,
  createFrozenTrimRange,
  resolveEffectivePlayerRange,
  shouldDisplayAlignmentMetric,
  DEFAULT_TECHNIQUE_ACCORDIONS,
} from '../utils/videoCompressor';
import { MAX_ANALYSIS_CLIP_SECONDS, MAX_TRIM_SECONDS, ANALYSIS_VIEW_TABS } from '../components/VideoPoseAnalysisModal';
import { FloatingVideoAnalysisPill, type BackgroundVideoAnalysisJob } from '../context/VideoAnalysisQueueContext';
import { AlignmentInspectModal } from '../components/AlignmentInspectModal';

describe('60s Sliding-Window Video Trimmer', () => {
  it('sets MAX_TRIM_SECONDS and MAX_ANALYSIS_CLIP_SECONDS to 60s so 47s clips are not truncated', () => {
    expect(MAX_TRIM_SECONDS).toBe(60.0);
    expect(MAX_ANALYSIS_CLIP_SECONDS).toBe(60.0);
    const full47s = computeSlidingTrimWindow(0, 47.0, 47.0, MAX_TRIM_SECONDS);
    expect(full47s).toEqual({ start: 0, end: 47.0 });
  });

  it('slides window across a 75s video while preserving exact span', () => {
    const { start, end } = computeSlidingTrimWindow(12.34, 25.0, 75.0, MAX_ANALYSIS_CLIP_SECONDS);
    expect(start).toBe(12.3);
    expect(end).toBe(37.3);
    expect(end - start).toBeCloseTo(25.0, 1);
  });

  it('clamps sliding window at video boundaries without shrinking span', () => {
    const atStart = computeSlidingTrimWindow(-5.0, 35.0, 60.0, MAX_ANALYSIS_CLIP_SECONDS);
    expect(atStart).toEqual({ start: 0, end: 35.0 });

    const atEnd = computeSlidingTrimWindow(50.0, 35.0, 60.0, MAX_ANALYSIS_CLIP_SECONDS);
    expect(atEnd).toEqual({ start: 25.0, end: 60.0 });
  });

  it('caps span at MAX_ANALYSIS_CLIP_SECONDS (60s)', () => {
    const capped = computeSlidingTrimWindow(10.0, 75.0, 90.0, MAX_ANALYSIS_CLIP_SECONDS);
    expect(capped.end - capped.start).toBe(60.0);
  });

  it('strictly bounds result player inside [startSec, endSec] without seeking outside trim', () => {
    expect(clampPlayerTimeToTrim(3.0, 10.0, 28.0, true)).toBe(10.0);
    expect(clampPlayerTimeToTrim(35.0, 10.0, 28.0, true)).toBeCloseTo(27.98, 2);
    expect(clampPlayerTimeToTrim(16.4, 10.0, 28.0, true)).toBe(16.4);
  });

  it('extracts 90° tkhd rotation and computes upright portrait output dimensions (outW < outH)', () => {
    const matrix90 = [0, 65536, 0, -65536, 0, 0, 0, 0, 1073741824];
    const rot = extractRotationFromMp4Matrix(matrix90);
    expect(rot).toBe(90);
    const dims = computeRotatedOutputDimensions(1920, 1080, 480, rot);
    expect(dims.outW).toBeLessThan(dims.outH);
    expect(dims.outW).toBe(480);
    expect(dims.outH).toBe(852);
  });

  it('keeps relative player clock strictly in [0, trimDuration] without 0:22 / 0:13 overflow', () => {
    const mid = computeRelativePlayerClock(22, 10, 34);
    expect(mid.relTime).toBe(12);
    expect(mid.trimDuration).toBe(24);
    expect(mid.progressPct).toBe(50);

    const overflow = computeRelativePlayerClock(45, 10, 34);
    expect(overflow.relTime).toBe(24);
    expect(overflow.relTime).toBeLessThanOrEqual(overflow.trimDuration);
  });

  it('formats Alignment metrics in Spanish without English keys or degree signs on ratios', () => {
    expect(formatAlignmentMetric('elbow_deg', 162)).toEqual({ label: 'Ángulo de codo', formatted: '162°' });
    expect(formatAlignmentMetric('shoulder_abduction_deg', 58)).toEqual({ label: 'Abducción de hombro', formatted: '58°' });
    expect(formatAlignmentMetric('grip_ratio', 1.15)).toEqual({ label: 'Ancho de agarre', formatted: '1.15x' });
    expect(formatAlignmentMetric('forearm_inward', 0.15)).toEqual({ label: 'Inclinación de antebrazo', formatted: '15%' });
  });

  it('keeps frozenTrimRange (23.4s) immutable against active_window (7s) or player metadata overrides', () => {
    const frozen = createFrozenTrimRange(0, 23.4);
    const bogusActiveWindow = createFrozenTrimRange(5.0, 12.0); // 7s
    const resolved = resolveEffectivePlayerRange(frozen, bogusActiveWindow);
    expect(resolved.start).toBe(0);
    expect(resolved.end).toBe(23.4);
    expect(resolved.duration).toBe(23.4);
  });

  it('maps seekToRelative strictly inside [activeClip.start, activeClip.end] without active_window desync', () => {
    const activeClip = createFrozenTrimRange(9.4, 23.0);
    const seekToRelative = (relSec: number) =>
      activeClip.start + Math.max(0, Math.min(activeClip.duration, relSec));

    expect(seekToRelative(11.5)).toBeCloseTo(20.9, 2);
    expect(seekToRelative(-3.0)).toBeCloseTo(9.4, 2);
    expect(seekToRelative(99.0)).toBeCloseTo(23.0, 2);
  });

  it('shows RecordingGuideCard, persists "No volver a mostrar" in localStorage, and supports reopen', () => {
    const store: Record<string, string> = {};
    const mockStorage = {
      getItem: (k: string) => store[k] ?? null,
      setItem: (k: string, v: string) => { store[k] = v; },
      removeItem: (k: string) => { delete store[k]; },
    };

    expect(readGuideDismissed(mockStorage)).toBe(false);
    const html = renderToStaticMarkup(
      React.createElement(RecordingGuideCard, { visible: true, onDismiss: () => {} })
    );
    expect(html).toContain('Ángulo ideal');
    expect(html).toContain('Recorte limpio');
    expect(html).toContain('No volver a mostrar');

    writeGuideDismissed(true, mockStorage);
    expect(store[RECORDING_GUIDE_STORAGE_KEY]).toBe('1');
    expect(readGuideDismissed(mockStorage)).toBe(true);

    const hiddenHtml = renderToStaticMarkup(
      React.createElement(RecordingGuideCard, { visible: false, onDismiss: () => {} })
    );
    expect(hiddenHtml).toBe('');
  });

  it('renders InsufficientQualityCard with "Ajustar recorte y reintentar" and no fake RIR cards', () => {
    const html = renderToStaticMarkup(
      React.createElement(InsufficientQualityCard, {
        reason: 'No se detecta suficiente parte de la serie o el inicio incluye demasiado tiempo sin persona en plano.',
        onAdjustTrimAndRetry: () => {},
      })
    );
    expect(html).toContain('Ajustar recorte y reintentar');
    expect(html).toContain('No se detecta suficiente parte de la serie');
    expect(html).not.toContain('RIR 4+');
  });

  it('exposes exactly 2 analysis tabs (Intensidad and Técnica)', () => {
    expect(ANALYSIS_VIEW_TABS.map((t) => t.id)).toEqual(['intensity', 'technique']);
    expect(ANALYSIS_VIEW_TABS.map((t) => t.label)).toEqual(['Intensidad', 'Técnica']);
  });

  it('removes Fantasma, Modificar en Modal, and loose .length && while rendering 4 Técnica accordions', async () => {
    const fs = await import('fs');
    const path = await import('path');
    const modalSrc = fs.readFileSync(
      path.resolve(__dirname, '../components/VideoPoseAnalysisModal.tsx'),
      'utf8'
    );
    expect(modalSrc).not.toContain('Fantasma');
    expect(modalSrc).not.toContain('Modificar en Modal');
    expect(modalSrc).not.toMatch(/\.length\s*&&/);

    expect(modalSrc).toContain('Alineación Clave');
    expect(modalSrc).toContain('Brazo de Momento (Radiografía)');
    expect(modalSrc).toContain('Perfil de Palanca / Máquina');
    expect(modalSrc).toContain('Hitos Clave');
    expect(modalSrc).toContain('Estímulo y Volumen');
    expect(modalSrc).toContain('Sin reps suficientes para estimar VBT (usando tu RIR percibido)');
  });

  it('keeps Brazo de Momento and Hitos Clave collapsed by default, Desglose only in Intensidad, and single-rep HUD', async () => {
    const fs = await import('fs');
    const path = await import('path');
    const modalSrc = fs.readFileSync(
      path.resolve(__dirname, '../components/VideoPoseAnalysisModal.tsx'),
      'utf8'
    );
    expect(modalSrc).toContain('const [accAlignmentOpen, setAccAlignmentOpen] = useState<boolean>(true);');
    expect(modalSrc).toContain('const [accMomentOpen, setAccMomentOpen] = useState<boolean>(false);');
    expect(modalSrc).toContain('const [accCuesOpen, setAccCuesOpen] = useState<boolean>(false);');
    expect(modalSrc).toContain('setAccMomentOpen(DEFAULT_TECHNIQUE_ACCORDIONS.moment);');
    expect(DEFAULT_TECHNIQUE_ACCORDIONS.moment).toBe(false);
    expect(DEFAULT_TECHNIQUE_ACCORDIONS.cues).toBe(false);
    expect(DEFAULT_TECHNIQUE_ACCORDIONS.alignment).toBe(true);
    expect(modalSrc).toContain("activeView === 'intensity' && analysisData && analysisData.analysis_quality !== 'insufficient' && analysisData.repetitions_summary.length > 0");
    expect(modalSrc).toContain('REP #${currentFrame.rep_number} · ${phaseLabel} · ${relVelPct}% vel.');
  });

  it('filters irrelevant angle pills by exercise region in Alineación Clave', () => {
    expect(shouldDisplayAlignmentMetric('hip_deg', 'romanian_deadlift', 'lateral_right')).toBe(true);
    expect(shouldDisplayAlignmentMetric('knee_deg', 'romanian_deadlift', 'lateral_right')).toBe(true);
    expect(shouldDisplayAlignmentMetric('torso_deg', 'romanian_deadlift', 'lateral_right')).toBe(true);
    expect(shouldDisplayAlignmentMetric('elbow_deg', 'romanian_deadlift', 'lateral_right')).toBe(false);
    expect(shouldDisplayAlignmentMetric('shoulder_abduction_deg', 'romanian_deadlift', 'lateral_right')).toBe(false);

    expect(shouldDisplayAlignmentMetric('elbow_deg', 'incline_press', 'frontal')).toBe(true);
    expect(shouldDisplayAlignmentMetric('grip_ratio', 'incline_press', 'frontal')).toBe(true);
    expect(shouldDisplayAlignmentMetric('knee_deg', 'incline_press', 'frontal')).toBe(false);
    expect(shouldDisplayAlignmentMetric('ankle_deg', 'incline_press', 'frontal')).toBe(false);
  });

  it('renders FloatingVideoAnalysisPill while modal is closed and hides live skeleton/angles for standard users', async () => {
    const runningJob: BackgroundVideoAnalysisJob = {
      id: 'job_1',
      status: 'analyzing',
      progress: 48,
      stageMessage: 'Analizando cinemática...',
      exerciseId: 'romanian_deadlift',
      exerciseName: 'Peso Muerto Rumano',
      targetMuscle: 'Isquiosurales (Femoral)',
      loadType: 'free_weight',
      fileName: 'rdl.mp4',
      videoObjectUrl: 'blob:rdl',
      trimmedBlobUrl: null,
      trimRange: { start: 10, end: 32, duration: 22 },
      frozenTrimRange: { start: 10, end: 32, duration: 22 },
      checkIn: {
        completed: true,
        subjectiveRir: 'RIR 1–2 (Cerca del fallo)',
        perceivedMuscle: 'Músculo objetivo',
      },
      perceivedRir: 1.5,
      perceivedRirLabel: 'RIR 1–2 (Cerca del fallo)',
      perceivedFocus: 'Músculo objetivo',
      result: null,
      errorMessage: null,
    };
    expect(runningJob.checkIn.completed).toBe(true);
    expect(runningJob.frozenTrimRange?.start).toBe(10);
    expect(runningJob.frozenTrimRange?.end).toBe(32);
    expect(computeRelativePlayerClock(10, 10, 32).relTime).toBe(0);
    expect(computeRelativePlayerClock(32, 10, 32).relTime).toBe(22);
    const runningHtml = renderToStaticMarkup(
      React.createElement(FloatingVideoAnalysisPill, {
        job: runningJob,
        isModalOpen: false,
        onOpenModal: () => {},
        onRetry: () => {},
        onDismiss: () => {},
      })
    );
    expect(runningHtml).toContain('Analizando Peso Muerto Rumano...');
    expect(runningHtml).toContain('48%');

    const completedHtml = renderToStaticMarkup(
      React.createElement(FloatingVideoAnalysisPill, {
        job: { ...runningJob, status: 'completed', progress: 100 },
        isModalOpen: false,
        onOpenModal: () => {},
        onRetry: () => {},
        onDismiss: () => {},
      })
    );
    expect(completedHtml).toContain('Análisis listo · Ver resultados');

    const fs = await import('fs');
    const path = await import('path');
    const modalSrc = fs.readFileSync(
      path.resolve(__dirname, '../components/VideoPoseAnalysisModal.tsx'),
      'utf8'
    );
    expect(modalSrc).toContain('Continuar en segundo plano');
    expect(modalSrc).toContain('const [showLeverArms, setShowLeverArms] = useState<boolean>(false);');
    expect(modalSrc).toContain('{isSuperUser && showLeverArms && (');
    expect(modalSrc).not.toContain('Cadera: ${Math.round(currentFrame?.angles?.hip ?? 120)}°');
    expect(modalSrc).not.toContain('Codo: ${Math.round(currentFrame?.angles?.elbow ?? 90)}°');
    expect(modalSrc).toContain('bg-[#F59E0B]');
    expect(modalSrc).toContain('bg-[#38BDF8]');
    expect(modalSrc).toContain('qJob.checkIn?.completed');
    expect(modalSrc).toContain('const startAnalysisJob = async () =>');
    expect(modalSrc).toContain('if (!video) return;');
    expect(modalSrc).not.toContain('if (!canvas || !video) return;');
    expect(modalSrc).toContain('seekToRelative(rep.start_sec ?? rep.start_time ?? rep.valley_sec ?? 0);');
    expect(clampPlayerTimeToTrim(10 + 18.4, 10, 45, true)).toBeCloseTo(28.4, 2);
    expect(modalSrc).toContain('moment_arm_applicable !== false');
  });

  it('renders AlignmentInspectModal with precision SVG arcs, vertical shin reference in Hip Thrust, and timestamp jump', () => {
    const html = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame: {
          id: 'contraction',
          title: '2. Bloqueo',
          phase_label: 'Bloqueo',
          frame_idx: 45,
          timestamp_sec: 10.5,
          snapshot_b64: 'ZmFrZQ==',
          status: 'optimal',
          metrics: { hip_deg: 175, knee_deg: 90 },
          clinical_note: 'Tibia vertical en bloqueo (~90°).',
          joint_overlay: {
            shoulder: [320, 480],
            hip: [480, 520],
            knee: [650, 560],
            ankle: [660, 840],
          },
          angle_arcs: [
            { id: 'hip', label: 'Cadera', degrees: 175, a: 'shoulder', vertex: 'hip', b: 'knee', color: '#F59E0B' },
            { id: 'knee', label: 'Rodilla', degrees: 90, a: 'hip', vertex: 'knee', b: 'ankle', color: '#38BDF8' },
          ],
        },
        cardTitle: '2. Bloqueo',
        exerciseType: 'hip_thrust',
        cameraPlane: 'lateral',
        isHipThrust: true,
        onClose: () => {},
        onJumpToTimestamp: () => {},
      })
    );
    expect(html).toContain('alignment-inspect-modal');
    expect(html).toContain('<svg viewBox="0 0 1000 1000"');
    expect(html).toContain('175°');
    expect(html).toContain('90°');
    expect(html).toContain('Ver ángulos: ON');
    expect(html).toContain('Ir a este instante en el vídeo (10.5s)');
  });
});
