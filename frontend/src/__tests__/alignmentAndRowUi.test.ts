import React from 'react';
import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AlignmentInspectModal } from '../components/AlignmentInspectModal';
import { resolveUnifiedPrimaryMuscle } from '../components/VideoPoseAnalysisModal';
import type { AlignmentFrame, BiomechanicsAnalysisResponse } from '../services/modalBiomechanicsClient';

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
});
