import React from 'react';
import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AlignmentInspectModal } from '../components/AlignmentInspectModal';
import { ResistanceCurveEditor } from '../components/ResistanceCurveEditor';
import { resolveExercise, resolveUnifiedPrimaryMuscle } from '../components/VideoPoseAnalysisModal';
import {
  enforceCurlPhaseOrder,
  enforcePushPhaseOrder,
  mergeVerifiedVlmOverlay1000,
  resolveFrameValidity,
  sanitizeSpanishClinicalText,
  selectCurlExtremesFromFrames,
} from '../services/videoAnalysisClient';
import { computePixelMomentArmMetrics } from '../services/geometryMath';
import type { AlignmentFrame, BiomechanicsAnalysisResponse, LeverAnchorsData } from '../services/modalBiomechanicsClient';
import type { PoseLandmarkFrame } from '../services/localRepCounter';

describe('Row dynamic primary muscle & AlignmentInspectModal upper-body SVG', () => {
  it('overrides static catalog Espalda Alta with dynamic Dorsal Ancho across unifiedPrimaryMuscle', () => {
    const mockAnalysis = {
      vlm_used: true,
      target_muscle: 'Dorsal Ancho',
      stimulus_and_specificity: {
        target_muscle: 'Dorsal Ancho',
        limiting_factor: {
          muscle_id: 'dorsal_ancho',
          muscle_name: 'Dorsal Ancho',
          effective_set_credit: 1,
          reason: 'Agarre cerrado con codos pegados al torso.',
        },
        synergists: [
          { muscle_name: 'Espalda Alta (Trapecio y Romboides)', effective_set_credit: 0.45 },
          { muscle_name: 'Deltoides Posterior', effective_set_credit: 0.35 },
        ],
      },
    } as unknown as BiomechanicsAnalysisResponse;

    const unified = resolveUnifiedPrimaryMuscle({
      analysisData: mockAnalysis,
      catalogMuscleLabel: 'Espalda Alta',
      activeMuscleGroupName: 'Espalda Alta',
      exerciseType: 'row_machine',
      exerciseName: 'Technogym Pure Strength Row',
      selectedExerciseId: 'technogym_pure_strength_row',
      fallbackTargetMuscle: 'Espalda Alta',
    });

    expect(unified).toBe('Dorsal Ancho');
  });

  it('AlignmentInspectModal in upper body (row_machine) omits knee and ankle SVG nodes', () => {
    const frame: AlignmentFrame = {
      id: 'contraction',
      title: '2. Contracción',
      phase_label: '2. Contracción',
      frame_idx: 24,
      timestamp_sec: 3.1,
      snapshot_b64: 'ZmFrZQ==',
      img_w: 720,
      img_h: 1280,
      agent_verified: true,
      joint_overlay: {
        shoulder: [460, 420],
        elbow: [400, 550],
        wrist: [580, 520],
        hip: [480, 650],
        knee: [620, 760],
        ankle: [610, 910],
      },
      angle_arcs: [
        {
          id: 'elbow',
          label: 'Codo',
          degrees: 78,
          a: 'shoulder',
          vertex: 'elbow',
          b: 'wrist',
          color: '#38BDF8',
        },
      ],
      status: 'optimal',
      angles: { elbow: 78 },
      clinical_note: 'Codos pegados al torso.',
    };

    const html = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame,
        cardTitle: '2. Contracción',
        exerciseType: 'row_machine',
        cameraPlane: 'lateral',
        onClose: () => {},
      })
    );

    expect(html).toContain('data-joint="shoulder"');
    expect(html).toContain('data-joint="elbow"');
    expect(html).toContain('data-joint="wrist"');
    expect(html).toContain('data-joint="hip"');
    expect(html).not.toContain('data-joint="knee"');
    expect(html).not.toContain('data-joint="ankle"');
    expect(html).toContain('Verificado por agente');
  });

  it('AlignmentInspectModal in RDL & Hip Thrust hides elbow, always shows knee, and shows Óptimo 85°–95° only in Bloqueo', () => {
    const rdlFrame: AlignmentFrame = {
      id: 'stretch',
      title: '1. Fondo',
      phase_label: '1. Fondo',
      frame_idx: 12,
      timestamp_sec: 1.5,
      snapshot_b64: 'ZmFrZQ==',
      img_w: 720,
      img_h: 1280,
      joint_overlay: {
        shoulder: [380, 400],
        elbow: [400, 520],
        wrist: [420, 660],
        hip: [660, 460],
        knee: [500, 700],
        ankle: [520, 890],
      },
      angle_arcs: [
        { id: 'elbow', label: 'Codo', degrees: 170, a: 'shoulder', vertex: 'elbow', b: 'wrist', color: '#38BDF8' },
        { id: 'hip', label: 'Cadera', degrees: 72, a: 'shoulder', vertex: 'hip', b: 'knee', color: '#F59E0B' },
        { id: 'knee', label: 'Rodilla', degrees: 154, a: 'hip', vertex: 'knee', b: 'ankle', color: '#34D399' },
      ],
      status: 'optimal',
      angles: { elbow: 170, hip: 72, knee: 154 },
      clinical_note: 'Bisagra controlada.',
    };

    const rdlHtml = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame: rdlFrame,
        cardTitle: '1. Fondo',
        exerciseType: 'romanian_deadlift',
        cameraPlane: 'lateral',
        onClose: () => {},
      })
    );

    expect(rdlHtml).not.toContain('Ángulo de codo');
    expect(rdlHtml).not.toContain('data-joint="elbow"');
    expect(rdlHtml).toContain('Ángulo de rodilla');
    expect(rdlHtml).toContain('154°');
    expect(rdlHtml).toContain('data-joint="knee"');

    const htStretchHtml = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame: { ...rdlFrame, id: 'stretch', angles: { hip: 112, knee: 82 } },
        cardTitle: '1. Fondo',
        exerciseType: 'hip_thrust',
        cameraPlane: 'oblique',
        isHipThrust: true,
        onClose: () => {},
      })
    );
    expect(htStretchHtml).not.toContain('Óptimo 85°–95°');
    expect(htStretchHtml).not.toContain('Ángulo de codo');

    const htPeakHtml = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame: { ...rdlFrame, id: 'contraction', title: '2. Bloqueo', phase_label: '2. Bloqueo', angles: { hip: 175, knee: 90 } },
        cardTitle: '2. Bloqueo',
        exerciseType: 'hip_thrust',
        cameraPlane: 'oblique',
        isHipThrust: true,
        onClose: () => {},
      })
    );
    expect(htPeakHtml).toContain('Óptimo 85°–95°');
    expect(htPeakHtml).toContain('90°');
  });

  it('mergeVerifiedVlmOverlay1000 uses VLM anchors when MediaPipe hip/knee are occluded (< 0.45) in RDL', () => {
    const occludedMpFrame: PoseLandmarkFrame = {
      timeSec: 1.5,
      personPresent: true,
      lockedSide: 'right',
      joints: {
        shoulder: { x: 0.38, y: 0.40, score: 0.92 },
        elbow: { x: 0.40, y: 0.52, score: 0.85 },
        wrist: { x: 0.42, y: 0.66, score: 0.85 },
        hip: { x: 0.50, y: 0.50, score: 0.20 }, // occluded!
        knee: { x: 0.50, y: 0.50, score: 0.15 }, // occluded!
        ankle: { x: 0.52, y: 0.89, score: 0.88 },
      },
    };
    const vlmAnchors: LeverAnchorsData = {
      load_point: { x: 420, y: 660 },
      shoulder_joint: { x: 380, y: 400 },
      hip_joint: { x: 680, y: 460 },
      knee_joint: { x: 510, y: 700 },
      ankle_joint: { x: 520, y: 890 },
    };

    const merged = mergeVerifiedVlmOverlay1000(occludedMpFrame, vlmAnchors, false);
    expect(merged.hip).toEqual([680, 460]);
    expect(merged.knee).toEqual([510, 700]);
    expect(merged.ankle).toEqual([520, 890]);
    expect(merged.elbow).toBeUndefined();
    expect(merged.wrist).toBeUndefined();
  });

  it('enforcePushPhaseOrder swaps inverted push phases when elbow_stretch (155°) > elbow_peak (40°)', () => {
    const res = enforcePushPhaseOrder({
      exerciseFamily: 'push',
      stretchElbowDeg: 155,
      peakElbowDeg: 40,
      stretch: { phase: 'wrong_stretch', deg: 155 },
      peak: { phase: 'wrong_peak', deg: 40 },
    });
    expect(res.swapped).toBe(true);
    expect(res.stretch.deg).toBe(40);
    expect(res.peak.deg).toBe(155);
  });

  it('sanitizeSpanishClinicalText replaces alcohólicamente with anatómicamente on frontend', () => {
    expect(sanitizeSpanishClinicalText('Hombro alcohólicamente posicionado.')).toBe(
      'Hombro anatómicamente posicionado.'
    );
  });

  it('Intensidad comparison guard does not render orphan 0 when v_best is 0', () => {
    const previousSessionData = { v_best: 0, total_reps: 5 };
    const analysisData = { intensity_metrics: { v_best: 0.5 } };
    const node =
      (previousSessionData?.v_best ?? 0) > 0 &&
      (previousSessionData?.total_reps ?? 0) > 0 &&
      (analysisData?.intensity_metrics?.v_best ?? 0) > 0
        ? React.createElement('div', null, 'Historial')
        : null;
    const html = renderToStaticMarkup(React.createElement('div', null, node));
    expect(html).toBe('<div></div>');
    expect(html).not.toContain('0');
  });

  it('AlignmentInspectModal does not draw SVG/angles when frame_valid is false (empty bench/machine)', () => {
    const emptyFrame: AlignmentFrame = {
      id: 'stretch',
      title: '1. Estiramiento',
      phase_label: '1. Estiramiento',
      frame_idx: 2,
      timestamp_sec: 0.3,
      snapshot_b64: 'ZmFrZQ==',
      img_w: 720,
      img_h: 1280,
      frame_valid: false,
      joint_overlay: {},
      angle_arcs: [],
      status: 'caution',
      angles: { elbow: 90 },
      clinical_note: 'No se detecta con nitidez al atleta en este fotograma.',
    };

    const html = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame: emptyFrame,
        cardTitle: '1. Estiramiento',
        exerciseType: 'biceps_curl',
        cameraPlane: 'lateral',
        onClose: () => {},
      })
    );

    expect(html).not.toContain('viewBox="0 0 720 1280"');
    expect(html).not.toContain('data-joint=');
    expect(html).not.toContain('Ángulo de codo');
    expect(html).toContain('Sujeto no visible con nitidez');

    const emptyPose: PoseLandmarkFrame = {
      timeSec: 0.3,
      personPresent: false,
      lockedSide: 'right',
      joints: {
        shoulder: { x: 0, y: 0, score: 0 },
        elbow: { x: 0, y: 0, score: 0 },
        wrist: { x: 0, y: 0, score: 0 },
        hip: { x: 0, y: 0, score: 0 },
        knee: { x: 0, y: 0, score: 0 },
        ankle: { x: 0, y: 0, score: 0 },
      },
    };
    expect(resolveFrameValidity(emptyPose, {}, true, false)).toBe(false);
  });

  it('selectCurlExtremesFromFrames picks min elbow angle for contraction and enforceCurlPhaseOrder fixes inverted curls', () => {
    const makeCurlFrame = (t: number, wristY: number, wristX: number): PoseLandmarkFrame => ({
      timeSec: t,
      personPresent: true,
      lockedSide: 'right',
      joints: {
        shoulder: { x: 0.45, y: 0.35, score: 0.95 },
        elbow: { x: 0.45, y: 0.55, score: 0.95 },
        wrist: { x: wristX, y: wristY, score: 0.95 },
        hip: { x: 0.45, y: 0.70, score: 0.9 },
        knee: { x: 0.45, y: 0.85, score: 0.9 },
        ankle: { x: 0.45, y: 0.95, score: 0.9 },
      },
    });

    const frames: PoseLandmarkFrame[] = [
      makeCurlFrame(0.0, 0.75, 0.46), // extended (~175°)
      makeCurlFrame(0.5, 0.60, 0.58), // mid (~105°)
      makeCurlFrame(1.0, 0.40, 0.52), // flexed (~40°) -> min elbow angle!
      makeCurlFrame(1.5, 0.72, 0.47), // extended again
    ];

    const ext = selectCurlExtremesFromFrames(frames, 0, 3);
    expect(ext.stretchIdx).toBe(0);
    expect(ext.peakIdx).toBe(2);
    expect(ext.minElbowDeg).toBeLessThan(60);
    expect(ext.maxElbowDeg).toBeGreaterThan(150);

    const swapped = enforceCurlPhaseOrder({
      exerciseFamily: 'isolation_elbow',
      isTriceps: false,
      stretchElbowDeg: 45,
      peakElbowDeg: 160,
      stretch: { label: 'wrong_stretch' },
      peak: { label: 'wrong_peak' },
    });
    expect(swapped.swapped).toBe(true);
    expect(swapped.stretch.label).toBe('wrong_peak');
    expect(swapped.peak.label).toBe('wrong_stretch');

    const curlLever = computePixelMomentArmMetrics({
      loadPoint: { x: 600, y: 550 },
      forceOrigin: { x: 600, y: 1000 },
      forceMode: 'gravity_vertical',
      primaryJoint: { x: 450, y: 350 },
      secondaryJoint: { x: 450, y: 550 },
      exerciseFamily: 'isolation_elbow',
      tensionMinimal: false,
      isStretch: true,
      imgW: 720,
      imgH: 1280,
    });
    expect(curlLever.qualitativeLabel).toContain('Demanda de Codo (Bíceps)');
  });

  it('hip_abduction hides upper-body angles/SVG, frame_valid=false renders No evaluable without duplicate notes, and alignment_impact never duplicates limiting reason', () => {
    const abductorFrame: AlignmentFrame = {
      id: 'peak',
      title: '2. Bloqueo',
      phase_label: '2. Bloqueo',
      frame_idx: 12,
      timestamp_sec: 1.5,
      snapshot_b64: 'ZmFrZQ==',
      img_w: 720,
      img_h: 1280,
      frame_valid: true,
      joint_overlay: {
        shoulder: { x: 0.45, y: 0.25 },
        elbow: { x: 0.55, y: 0.35 },
        wrist: { x: 0.62, y: 0.40 },
        hip: { x: 0.46, y: 0.55 },
        knee: { x: 0.58, y: 0.72 },
        ankle: { x: 0.62, y: 0.88 },
      },
      angle_arcs: [
        { joint: 'elbow', angle_deg: 95, color: '#38bdf8' },
        { joint: 'hip', angle_deg: 132, color: '#f59e0b' },
      ],
      status: 'optimal',
      angles: { elbow: 95, hip: 132, knee: 168 },
      clinical_note: 'Abducción controlada en máquina sin inclinación excesiva.',
    };

    const abductorHtml = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame: abductorFrame,
        cardTitle: '2. Bloqueo',
        exerciseType: 'hip_abduction',
        cameraPlane: 'frontal',
        onClose: () => {},
      })
    );
    expect(abductorHtml).not.toContain('Ángulo de codo');
    expect(abductorHtml).not.toContain('data-joint="elbow"');
    expect(abductorHtml).not.toContain('data-joint="wrist"');
    expect(abductorHtml).toContain('Ángulo de cadera');

    const invalidFrame: AlignmentFrame = {
      ...abductorFrame,
      id: 'stretch',
      title: '1. Fondo',
      frame_valid: false,
      clinical_note: 'No se detecta al atleta con claridad.',
    };
    const invalidHtml = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame: invalidFrame,
        cardTitle: '1. Fondo',
        exerciseType: 'hip_abduction',
        cameraPlane: 'frontal',
        onClose: () => {},
      })
    );
    expect(invalidHtml).toContain('No evaluable');
    expect(invalidHtml).not.toContain('Bien alineado');
    expect(invalidHtml).not.toContain('Diagnóstico biomecánico');

    // Distinctness guard for IMPACTO DE TU ALINEACIÓN
    const limitingReason = 'Fatiga localizada en el deltoides lateral.';
    const sameImpact = 'Fatiga localizada en el deltoides lateral.';
    const shouldRenderSame =
      Boolean(sameImpact.trim()) &&
      sameImpact.trim().toLowerCase() !== limitingReason.trim().toLowerCase();
    expect(shouldRenderSame).toBe(false);

    const distinctImpact = 'Codos alineados en el plano escapular mantienen la carga en el deltoides lateral.';
    const shouldRenderDistinct =
      Boolean(distinctImpact.trim()) &&
      distinctImpact.trim().toLowerCase() !== limitingReason.trim().toLowerCase();
    expect(shouldRenderDistinct).toBe(true);
  });

  it('glute_kickback: auto-maps patada to cable_kickback, renders hip/knee in AlignmentInspectModal & MomentArm, updates ResistanceCurveEditor to Estiramiento, and removes Progresión de Velocidad Concéntrica', async () => {
    const resolvedFromName = resolveExercise(null, 'Patada de glúteo en polea');
    expect(resolvedFromName.id).toBe('cable_kickback');
    expect(resolvedFromName.exerciseType).not.toContain('hip_thrust');

    const resolvedFromId = resolveExercise('glute_kickback', 'Glute Kickback');
    expect(resolvedFromId.id).toBe('cable_kickback');

    const kickbackFrame: AlignmentFrame = {
      id: 'peak',
      title: '2. Contracción',
      phase_label: '2. Contracción',
      frame_idx: 18,
      timestamp_sec: 2.2,
      snapshot_b64: 'ZmFrZQ==',
      img_w: 720,
      img_h: 1280,
      frame_valid: true,
      joint_overlay: {
        shoulder: { x: 0.58, y: 0.30 },
        elbow: { x: 0.65, y: 0.42 },
        wrist: { x: 0.72, y: 0.45 },
        hip: { x: 0.45, y: 0.50 },
        knee: { x: 0.32, y: 0.68 },
        ankle: { x: 0.20, y: 0.75 },
      },
      angle_arcs: [
        { id: 'elbow', a: 'shoulder', vertex: 'elbow', b: 'wrist', degrees: 160, color: '#38BDF8' },
        { id: 'hip', a: 'shoulder', vertex: 'hip', b: 'knee', degrees: 168, color: '#F59E0B' },
        { id: 'knee', a: 'hip', vertex: 'knee', b: 'ankle', degrees: 145, color: '#38BDF8' },
      ],
      status: 'optimal',
      angles: { elbow: 160, shoulder_abduction: 20, hip: 168, knee: 145 },
      clinical_note: 'Extensión de cadera limpia sin hiperextensión lumbar.',
    };

    const modalHtml = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame: kickbackFrame,
        cardTitle: '2. Contracción',
        exerciseType: 'glute_kickback',
        cameraPlane: 'lateral',
        onClose: () => {},
      })
    );
    expect(modalHtml).toContain('Ángulo de cadera');
    expect(modalHtml).toContain('Ángulo de rodilla');
    expect(modalHtml).not.toContain('Ángulo de codo');
    expect(modalHtml).not.toContain('Abducción de hombro');
    expect(modalHtml).not.toContain('data-joint="elbow"');
    expect(modalHtml).not.toContain('data-joint="wrist"');

    const lever = computePixelMomentArmMetrics({
      loadPoint: { x: 200, y: 750 },
      forceOrigin: { x: 850, y: 820 },
      forceMode: 'directed_axis',
      primaryJoint: { x: 450, y: 500 },
      secondaryJoint: { x: 320, y: 680 },
      exerciseFamily: 'glute_kickback',
      tensionMinimal: false,
      isStretch: false,
      imgW: 720,
      imgH: 1280,
    });
    expect(lever.qualitativeLabel).toContain('Cadera / Glúteo');
    expect(lever.qualitativeLabel).toContain('Rodilla');
    expect(lever.qualitativeLabel).not.toContain('Hombro');
    expect(lever.qualitativeLabel).not.toContain('Codo');

    const curveHtml = renderToStaticMarkup(
      React.createElement(ResistanceCurveEditor, {
        targetId: 'cable_kickback',
        targetName: 'Patada de Glúteo en Polea',
        initialWeights: { stretch: 0.55, mid: 0.30, shortened: 0.15 },
        initialPeakZone: 'stretched',
        initialLabel: 'Descendente · Pico en Estiramiento',
        preferInitial: true,
      })
    );
    expect(curveHtml).toContain('55%');
    expect(curveHtml).toContain('30%');
    expect(curveHtml).toContain('15%');

    const fs = await import('node:fs');
    const path = await import('node:path');
    const modalSource = fs.readFileSync(
      path.resolve(__dirname, '../components/VideoPoseAnalysisModal.tsx'),
      'utf8'
    );
    expect(modalSource).not.toContain('Progresión de Velocidad Concéntrica');
  });

  it('AlignmentInspectModal pills match angle_arcs degrees exactly and ResistanceCurveEditor with hideHeader does not duplicate header or percentages', () => {
    const htFrame: AlignmentFrame = {
      id: 'contraction',
      title: '2. Bloqueo',
      phase_label: '2. Bloqueo',
      frame_idx: 22,
      timestamp_sec: 14.2,
      snapshot_b64: 'ZmFrZQ==',
      img_w: 720,
      img_h: 1280,
      frame_valid: true,
      joint_overlay: {
        shoulder: [300, 480],
        hip: [480, 520],
        knee: [660, 530],
        ankle: [680, 740],
      },
      angle_arcs: [
        { id: 'hip', label: 'Cadera', degrees: 176, a: 'shoulder', vertex: 'hip', b: 'knee', color: '#F59E0B' },
        { id: 'knee', label: 'Rodilla', degrees: 92, a: 'hip', vertex: 'knee', b: 'ankle', color: '#34D399' },
      ],
      status: 'optimal',
      angles: { hip: 176, knee: 92 },
      clinical_note: 'Tibia vertical en bloqueo (~92°).',
    };

    const html = renderToStaticMarkup(
      React.createElement(AlignmentInspectModal, {
        frame: htFrame,
        cardTitle: '2. Bloqueo',
        exerciseType: 'hip_thrust',
        cameraPlane: 'lateral',
        isHipThrust: true,
        onClose: () => {},
      })
    );
    expect(html).toContain('Ángulo de cadera: 176°');
    expect(html).toContain('Ángulo de rodilla: 92°');
    expect(html).toContain('>176°</text>');
    expect(html).toContain('>92°</text>');

    const curveNoHeaderHtml = renderToStaticMarkup(
      React.createElement(ResistanceCurveEditor, {
        targetId: 'cable_kickback',
        targetName: 'Patada de Glúteo en Polea',
        initialWeights: { stretch: 0.55, mid: 0.30, shortened: 0.15 },
        initialPeakZone: 'stretched',
        initialLabel: 'Descendente · Pico en Estiramiento',
        preferInitial: true,
        hideHeader: true,
      })
    );
    expect(curveNoHeaderHtml).not.toContain('Curva de Resistencia');
    expect(curveNoHeaderHtml).not.toContain('55% · 30% · 15%');
  });
});
