import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PoseLandmarkFrame } from '../services/localRepCounter';

const {
  mockRunLocalPoseExtraction,
  mockDetectPersonInImage,
  mockBuildContactSheet,
  mockExtractTightGrid,
  mockRenderCombinedSheet,
} = vi.hoisted(() => ({
  mockRunLocalPoseExtraction: vi.fn(),
  mockDetectPersonInImage: vi.fn(async () => true),
  mockBuildContactSheet: vi.fn(),
  mockExtractTightGrid: vi.fn(),
  mockRenderCombinedSheet: vi.fn(),
}));

vi.mock('../services/localPoseEngine', () => ({
  runLocalPoseExtraction: mockRunLocalPoseExtraction,
  detectPersonInImageBase64: mockDetectPersonInImage,
  detectPersonBBoxInImageBase64: async (b64: string) => ({
    detected: await mockDetectPersonInImage(b64),
    bbox: null,
  }),
}));

vi.mock('../services/visualAgentCanvas', async () => {
  const actual = await vi.importActual<typeof import('../services/visualAgentCanvas')>(
    '../services/visualAgentCanvas'
  );
  return {
    ...actual,
    buildContactSheet: mockBuildContactSheet,
    extractTightCroppedGridFrame: mockExtractTightGrid,
    renderCombinedVerificationSheet: mockRenderCombinedSheet,
  };
});

import {
  classifyEquipmentType,
  computeMomentArm2dApplicable,
  computeRecommendedPulleyResistanceProfile,
  containsEmptySceneKeywords,
  enforceLateralRaisePhaseSeparation,
  enforceMinimumPhaseSeparation,
  mergeVerifiedVlmOverlay1000,
  runHybridVideoAnalysis,
} from '../services/videoAnalysisClient';

function buildRdlFrames(count = 60): PoseLandmarkFrame[] {
  const frames: PoseLandmarkFrame[] = [];
  for (let i = 0; i < count; i++) {
    const t = i / 15;
    const wave = 0.5 * (1 - Math.cos((2 * Math.PI * i) / 30));
    const shY = 0.25 + wave * 0.22;
    frames.push({
      timeSec: t,
      personPresent: true,
      lockedSide: 'right',
      joints: {
        shoulder: { x: 0.42, y: shY, score: 0.95 },
        elbow: { x: 0.43, y: shY + 0.14, score: 0.9 },
        wrist: { x: 0.42, y: shY + 0.28, score: 0.9 },
        hip: { x: 0.66, y: 0.48, score: 0.9 },
        knee: { x: 0.50, y: 0.70, score: 0.9 },
        ankle: { x: 0.52, y: 0.90, score: 0.92 },
      },
    });
  }
  return frames;
}

function buildHipThrustFrames(count = 60): PoseLandmarkFrame[] {
  const frames: PoseLandmarkFrame[] = [];
  for (let i = 0; i < count; i++) {
    const t = i / 15;
    const wave = 0.5 * (1 - Math.cos((2 * Math.PI * i) / 30));
    const hipY = 0.65 - wave * 0.25;
    frames.push({
      timeSec: t,
      personPresent: true,
      lockedSide: 'right',
      joints: {
        shoulder: { x: 0.36, y: 0.42, score: 0.9 },
        elbow: { x: 0.38, y: 0.48, score: 0.85 },
        wrist: { x: 0.42, y: 0.52, score: 0.85 },
        hip: { x: 0.52, y: hipY, score: 0.95 },
        knee: { x: 0.68, y: 0.44, score: 0.95 },
        ankle: { x: 0.69, y: 0.68, score: 0.9 },
      },
    });
  }
  return frames;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

describe('videoAnalysisClient (Universal Visual Agent)', () => {
  it('clean RDL case: calls /v1/verify-anchors universally, returns all_accurate=true and qualitative levels', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildRdlFrames(60);
    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
      decoderMode: 'webcodecs',
      poseLatencyMs: 300,
    });
    mockBuildContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55],
      tileTimestampsSec: [0, 0.33, 0.67, 1, 1.33, 1.67, 2, 2.33, 2.67, 3, 3.33, 3.67],
    });
    mockExtractTightGrid.mockResolvedValue({
      cleanHdBase64: 'ZmFrZV9oZA==',
      gridBase64: 'ZmFrZV9ncmlk',
      cropRect: { x: 0, y: 0, w: 1, h: 1 },
      mpWristCrop100: { x: 42, y: 66 },
      imgW: 720,
      imgH: 1280,
    });
    mockRenderCombinedSheet.mockResolvedValue('ZmFrZV9jb21iaW5lZA==');

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/v1/select-keyframes')) {
        return new Response(
          JSON.stringify({
            data: {
              scene_valid: true,
              invalid_reason: null,
              stretch_tile_idx: 3,
              peak_tile_idx: 6,
              camera_view: 'lateral',
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 350,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/v1/analyze-technique')) {
        return new Response(
          JSON.stringify({
            data: {
              facing_direction: 'left',
              occluded_parts: [],
              visual_reasoning: 'Mira a la izquierda; barra en X=42; cadera en X=72; rodilla en X=50.',
              stretch_anchors: {
                load_point: { x: 42, y: 66 },
                force_mode: 'gravity_vertical',
                hip_joint: { x: 72, y: 46 },
                knee_joint: { x: 50, y: 70 },
                tension_minimal: false,
              },
              peak_anchors: {
                load_point: { x: 49, y: 54 },
                force_mode: 'gravity_vertical',
                hip_joint: { x: 51, y: 48 },
                knee_joint: { x: 50, y: 70 },
                tension_minimal: true,
              },
              angles: {
                stretch: { hip_angle: 68, knee_angle: 162, torso_inclination: 78 },
                peak: { hip_angle: 176, knee_angle: 174, torso_inclination: 4 },
              },
              alignment_status: { stretch: 'optimal', peak: 'optimal' },
              clinical_notes: { stretch: 'Bisagra limpia.', peak: 'Bloqueo completo.' },
              primary_muscle: 'Isquiosurales (Femoral)',
              synergists: [{ muscle_name: 'Glúteo Mayor', effective_set_credit: 0.45 }],
              cues: [],
              moment_arm_applicable: true,
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 600,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/v1/verify-anchors')) {
        return new Response(
          JSON.stringify({
            data: {
              all_accurate: true,
              correction_note: '',
              stretch_corrections: {},
              peak_corrections: {},
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 250,
          }),
          { status: 200 }
        );
      }
      throw new Error(`Unexpected call to ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'romanian_deadlift',
        exerciseName: 'Peso Muerto Rumano',
        targetMuscle: 'Isquiosurales (Femoral)',
        loadType: 'free_weight',
      },
      'test-clean-rdl',
      { range: { startTime: 0, endTime: 4 }, videoUrl: 'blob:fake-rdl' }
    );

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(mockRenderCombinedSheet).toHaveBeenCalledTimes(1);
    expect(res.debug_pose_audit?.agent_self_corrected).toBe(false);
    expect(res.debug_pose_audit?.vlm_verify_s).toBeGreaterThan(0);
    expect(res.radiography?.stretch_lever_pct?.label).toContain('Demanda de Cadera: Muy Alta');
  });

  it('Remo Dorian (upper body): calls /v1/verify-anchors universally, applies stretch_corrections, and reports vlm_verify_s > 0', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildRdlFrames(60);
    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
      decoderMode: 'webcodecs',
      poseLatencyMs: 280,
    });
    mockBuildContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55],
      tileTimestampsSec: [0, 0.33, 0.67, 1, 1.33, 1.67, 2, 2.33, 2.67, 3, 3.33, 3.67],
    });
    mockExtractTightGrid.mockResolvedValue({
      cleanHdBase64: 'ZmFrZV9oZA==',
      gridBase64: 'ZmFrZV9ncmlk',
      cropRect: { x: 0, y: 0, w: 1, h: 1 },
      mpWristCrop100: { x: 75, y: 50 },
      imgW: 720,
      imgH: 1280,
    });
    mockRenderCombinedSheet.mockResolvedValue('ZmFrZV9jb21iaW5lZA==');

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/v1/select-keyframes')) {
        return new Response(
          JSON.stringify({
            data: {
              scene_valid: true,
              stretch_tile_idx: 3,
              peak_tile_idx: 6,
              camera_view: 'lateral',
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 300,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/v1/analyze-technique')) {
        return new Response(
          JSON.stringify({
            data: {
              facing_direction: 'right',
              occluded_parts: [],
              visual_reasoning: 'Remo Dorian en máquina.',
              stretch_anchors: {
                load_point: { x: 75, y: 50 },
                force_mode: 'directed_axis',
                force_origin: { x: 25, y: 48 },
                shoulder_joint: { x: 40, y: 38 },
                elbow_joint: { x: 58, y: 48 },
                wrist_joint: { x: 75, y: 50 },
                tension_minimal: false,
              },
              peak_anchors: {
                load_point: { x: 58, y: 52 },
                force_mode: 'directed_axis',
                force_origin: { x: 22, y: 50 },
                shoulder_joint: { x: 46, y: 42 },
                elbow_joint: { x: 40, y: 55 },
                wrist_joint: { x: 58, y: 52 },
                tension_minimal: false,
              },
              angles: {
                stretch: { elbow_angle: 160, shoulder_abduction: 35 },
                peak: { elbow_angle: 78, shoulder_abduction: 30 },
              },
              alignment_status: { stretch: 'optimal', peak: 'optimal' },
              clinical_notes: { stretch: 'OK', peak: 'OK' },
              primary_muscle: 'Espalda Alta',
              synergists: [],
              cues: [],
              moment_arm_applicable: true,
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 500,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/v1/verify-anchors')) {
        return new Response(
          JSON.stringify({
            data: {
              all_accurate: false,
              correction_note: 'Corregido load_point en estiramiento hacia la empuñadura.',
              stretch_corrections: {
                load_point: { x: 78, y: 52 },
              },
              peak_corrections: {},
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 400,
          }),
          { status: 200 }
        );
      }
      throw new Error(`Unexpected call to ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'machine_row',
        exerciseName: 'Remo Dorian en Máquina',
        targetMuscle: 'Espalda Alta',
        loadType: 'machine',
      },
      'test-verify-dorian',
      { range: { startTime: 0, endTime: 4 }, videoUrl: 'blob:fake-dorian' }
    );

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(mockRenderCombinedSheet).toHaveBeenCalledTimes(1);
    expect(res.debug_pose_audit?.agent_self_corrected).toBe(true);
    expect(res.debug_pose_audit?.vlm_verify_s).toBeGreaterThan(0);
    expect(res.equipment_type).toBe('guided_machine');
    expect(res.moment_arm_applicable).toBe(false);
    expect(res.radiography?.stretch_lever_anchors?.load_point.x).toBe(780);
    expect(res.alignment_frames?.[0]?.agent_verified).toBe(true);
  });

  it('Hip Thrust sets moment_arm_applicable=false', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildHipThrustFrames(60);
    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
      poseLatencyMs: 250,
    });
    mockBuildContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55],
      tileTimestampsSec: [0, 0.33, 0.67, 1, 1.33, 1.67, 2, 2.33, 2.67, 3, 3.33, 3.67],
    });
    mockExtractTightGrid.mockResolvedValue({
      cleanHdBase64: 'ZmFrZV9oZA==',
      gridBase64: 'ZmFrZV9ncmlk',
      cropRect: { x: 0, y: 0, w: 1, h: 1 },
      mpWristCrop100: null,
      imgW: 720,
      imgH: 1280,
    });
    mockRenderCombinedSheet.mockResolvedValue('ZmFrZV9jb21iaW5lZA==');

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/v1/select-keyframes')) {
          return new Response(
            JSON.stringify({
              data: {
                scene_valid: true,
                stretch_tile_idx: 0,
                peak_tile_idx: 3,
                camera_view: 'lateral',
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 300,
            }),
            { status: 200 }
          );
        }
        return new Response(
          JSON.stringify({
            data: {
              facing_direction: 'right',
              occluded_parts: [],
              visual_reasoning: 'Hip thrust lateral.',
              stretch_anchors: { load_point: { x: 50, y: 65 } },
              peak_anchors: { load_point: { x: 50, y: 40 }, tension_minimal: false },
              angles: { stretch: { knee_angle: 90 }, peak: { knee_angle: 90 } },
              alignment_status: { stretch: 'optimal', peak: 'optimal' },
              clinical_notes: { stretch: 'Fondo OK', peak: 'Bloqueo 90°' },
              primary_muscle: 'Glúteo Mayor',
              synergists: [],
              cues: [],
              moment_arm_applicable: false,
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 400,
          }),
          { status: 200 }
        );
      })
    );

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'hip_thrust',
        exerciseName: 'Hip Thrust',
        targetMuscle: 'Glúteo Mayor',
        loadType: 'free_weight',
      },
      'test-ht-2',
      { range: { startTime: 0, endTime: 4 }, videoUrl: 'blob:fake-ht-2' }
    );

    expect(res.moment_arm_applicable).toBe(false);
    expect(res.total_reps).toBe(2);
  });

  it('oblique Hip Thrust uses VLM anatomical angle as single source of truth across pill, SVG arc, and clinical_note', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildHipThrustFrames(60);
    // Give hip/knee/ankle oblique 2D coordinates whose projected angle differs from 90°
    for (const f of frames) {
      f.joints.hip = { x: 0.42, y: 0.48, score: 0.95 };
      f.joints.knee = { x: 0.65, y: 0.42, score: 0.95 };
      f.joints.ankle = { x: 0.78, y: 0.62, score: 0.95 };
    }

    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
      decoderMode: 'webcodecs',
      poseLatencyMs: 250,
    });
    mockBuildContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55],
      tileTimestampsSec: [0, 0.33, 0.67, 1, 1.33, 1.67, 2, 2.33, 2.67, 3, 3.33, 3.67],
    });
    mockExtractTightGrid.mockResolvedValue({
      cleanHdBase64: 'ZmFrZV9oZA==',
      gridBase64: 'ZmFrZV9ncmlk',
      cropRect: { x: 0, y: 0, w: 1, h: 1 },
      mpWristCrop100: null,
      imgW: 720,
      imgH: 1280,
    });
    mockRenderCombinedSheet.mockResolvedValue('ZmFrZV9jb21iaW5lZA==');

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/v1/select-keyframes')) {
          return new Response(
            JSON.stringify({
              data: {
                scene_valid: true,
                stretch_tile_idx: 0,
                peak_tile_idx: 3,
                camera_view: 'oblique',
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 300,
            }),
            { status: 200 }
          );
        }
        if (url.endsWith('/v1/analyze-technique')) {
          return new Response(
            JSON.stringify({
              data: {
                facing_direction: 'right',
                occluded_parts: [],
                visual_reasoning: 'Hip thrust plano oblicuo.',
                stretch_anchors: { load_point: { x: 50, y: 65 } },
                peak_anchors: { load_point: { x: 50, y: 40 }, tension_minimal: false },
                angles: { stretch: { hip_angle: 112, knee_angle: 86 }, peak: { hip_angle: 175, knee_angle: 90 } },
                alignment_status: { stretch: 'optimal', peak: 'optimal' },
                clinical_notes: {
                  stretch: 'Buena flexión inicial.',
                  peak: 'Tibia vertical en bloqueo (~90°): máximo aislamiento en Glúteo Mayor.',
                },
                primary_muscle: 'Glúteo Mayor',
                synergists: [],
                cues: [],
                moment_arm_applicable: false,
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 400,
            }),
            { status: 200 }
          );
        }
        return new Response(
          JSON.stringify({
            data: { all_accurate: true, correction_note: '', stretch_corrections: {}, peak_corrections: {} },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 200,
          }),
          { status: 200 }
        );
      })
    );

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'hip_thrust',
        exerciseName: 'Hip Thrust',
        targetMuscle: 'Glúteo Mayor',
        loadType: 'free_weight',
      },
      'test-ht-oblique',
      { range: { startTime: 0, endTime: 4 }, videoUrl: 'blob:fake-ht-oblique' }
    );

    const peakFrame = res.alignment_frames?.find((f) => f.id === 'contraction');
    const kneeArc = peakFrame?.angle_arcs?.find((a) => a.id === 'knee');
    expect(peakFrame?.angles?.knee).toBe(90);
    expect(kneeArc?.degrees).toBe(90);
    expect(peakFrame?.clinical_note).toContain('90°');
    expect(peakFrame?.angles?.elbow).toBeUndefined();
  });

  it('bicep_curl: selects real flexed contraction frame, runs /v1/verify-anchors and applies peak_corrections', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames: PoseLandmarkFrame[] = [];
    for (let i = 0; i < 45; i++) {
      const t = i / 15;
      const wave = 0.5 * (1 - Math.cos((2 * Math.PI * i) / 22));
      // wave=0 -> wrist down (0.75, extended); wave=1 -> wrist up near shoulder (0.40, flexed)
      const wy = 0.75 - wave * 0.35;
      const wx = 0.48 + Math.sin(wave * Math.PI) * 0.14;
      frames.push({
        timeSec: t,
        personPresent: true,
        lockedSide: 'right',
        joints: {
          shoulder: { x: 0.45, y: 0.35, score: 0.95 },
          elbow: { x: 0.45, y: 0.55, score: 0.95 },
          wrist: { x: wx, y: wy, score: 0.95 },
          hip: { x: 0.45, y: 0.70, score: 0.9 },
          knee: { x: 0.45, y: 0.85, score: 0.9 },
          ankle: { x: 0.45, y: 0.95, score: 0.9 },
        },
      });
    }

    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
      decoderMode: 'webcodecs_8fps',
      poseLatencyMs: 220,
    });
    mockBuildContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 4, 8, 11, 15, 19, 22, 26, 30, 34, 38, 42],
      tileTimestampsSec: [0, 0.27, 0.53, 0.73, 1, 1.27, 1.47, 1.73, 2, 2.27, 2.53, 2.8],
    });
    mockExtractTightGrid.mockResolvedValue({
      cleanHdBase64: 'ZmFrZV9oZA==',
      gridBase64: 'ZmFrZV9ncmlk',
      cropRect: { x: 0, y: 0, w: 1, h: 1 },
      mpWristCrop100: { x: 52, y: 40 },
      imgW: 720,
      imgH: 1280,
    });
    mockRenderCombinedSheet.mockResolvedValue('ZmFrZV9jb21iaW5lZA==');

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/v1/select-keyframes')) {
          // Deliberately return an extended frame (tile 0 -> ~170°) for peak_tile_idx to test fallback
          return new Response(
            JSON.stringify({
              data: {
                scene_valid: true,
                stretch_tile_idx: 0,
                peak_tile_idx: 6, // tile 6 is frame 22 (~extended 170°)!
                camera_view: 'lateral',
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 250,
            }),
            { status: 200 }
          );
        }
        if (url.endsWith('/v1/analyze-technique')) {
          return new Response(
            JSON.stringify({
              data: {
                facing_direction: 'right',
                occluded_parts: [],
                visual_reasoning: 'Curl de bíceps con mancuernas.',
                stretch_anchors: { load_point: { x: 48, y: 75 }, force_mode: 'gravity_vertical' },
                peak_anchors: { load_point: { x: 52, y: 42 }, force_mode: 'gravity_vertical' },
                angles: { stretch: { elbow_angle: 168 }, peak: { elbow_angle: 42 } },
                alignment_status: { stretch: 'optimal', peak: 'optimal' },
                clinical_notes: { stretch: 'Extensión controlada.', peak: 'Flexión máxima de bíceps.' },
                primary_muscle: 'Bíceps Braquial',
                synergists: [{ muscle_name: 'Braquial Anterior', effective_set_credit: 0.45 }],
                cues: [],
                moment_arm_applicable: true,
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 350,
            }),
            { status: 200 }
          );
        }
        return new Response(
          JSON.stringify({
            data: {
              all_accurate: false,
              correction_note: 'Ajustado agarre en contracción.',
              stretch_corrections: {},
              peak_corrections: { load_point: { x: 54, y: 40 } },
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 220,
          }),
          { status: 200 }
        );
      })
    );

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'biceps_curl',
        exerciseName: 'Curl de Bíceps con Mancuernas',
        targetMuscle: 'Bíceps Braquial',
        loadType: 'free_weight',
      },
      'test-biceps-curl',
      { range: { startTime: 0, endTime: 3 }, videoUrl: 'blob:fake-curl' }
    );

    const peakFrame = res.alignment_frames?.find((f) => f.id === 'contraction');
    expect(peakFrame?.angles?.elbow).toBeLessThan(70);
    expect(res.stimulus_and_specificity?.limiting_factor?.muscle_name).toBe('Bíceps Braquial');
    expect(res.debug_pose_audit?.agent_self_corrected).toBe(true);
    expect(res.radiography?.peak_lever_anchors?.load_point.x).toBe(540);
  });

  it('re-selects when VLM flags stretch_frame_valid=false and clears SVG/angles if frame remains invalid', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildRdlFrames(45);
    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
      decoderMode: 'webcodecs_8fps',
      poseLatencyMs: 200,
    });
    mockBuildContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 4, 8, 12, 16, 20, 24, 28, 32, 36, 40, 44],
      tileTimestampsSec: [0, 0.27, 0.53, 0.8, 1.07, 1.33, 1.6, 1.87, 2.13, 2.4, 2.67, 2.93],
    });
    mockExtractTightGrid.mockResolvedValue({
      cleanHdBase64: 'ZmFrZV9oZA==',
      gridBase64: 'ZmFrZV9ncmlk',
      cropRect: { x: 0, y: 0, w: 1, h: 1 },
      mpWristCrop100: null,
      imgW: 720,
      imgH: 1280,
    });
    mockRenderCombinedSheet.mockResolvedValue('ZmFrZV9jb21iaW5lZA==');

    let analyzeCount = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/v1/select-keyframes')) {
          return new Response(
            JSON.stringify({
              data: {
                scene_valid: true,
                stretch_tile_idx: 0,
                peak_tile_idx: 6,
                stretch_frame_valid: true,
                peak_frame_valid: true,
                camera_view: 'lateral',
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 200,
            }),
            { status: 200 }
          );
        }
        if (url.endsWith('/v1/analyze-technique')) {
          analyzeCount++;
          return new Response(
            JSON.stringify({
              data: {
                facing_direction: 'left',
                occluded_parts: ['hip'],
                stretch_frame_valid: false,
                peak_frame_valid: true,
                phase_order_valid: true,
                visual_reasoning: 'Sujeto ausente o cortado en estiramiento.',
                stretch_anchors: { load_point: { x: 50, y: 50 } },
                peak_anchors: { load_point: { x: 50, y: 50 }, tension_minimal: true },
                angles: { stretch: { hip_angle: 75, knee_angle: 150 }, peak: { hip_angle: 175, knee_angle: 175 } },
                alignment_status: { stretch: 'caution', peak: 'optimal' },
                clinical_notes: { stretch: 'Sujeto cortado.', peak: 'Bloqueo correcto.' },
                primary_muscle: 'Glúteo Mayor',
                synergists: [],
                cues: [],
                moment_arm_applicable: true,
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 300,
            }),
            { status: 200 }
          );
        }
        return new Response(
          JSON.stringify({
            data: {
              checklist: {
                subject_present_both: false,
                phases_distinct_and_correct: true,
                joints_on_anatomy: true,
                force_line_coherent: true,
              },
              stretch_frame_valid: false,
              peak_frame_valid: true,
              phase_order_valid: true,
              all_accurate: false,
              correction_note: 'Fotograma de estiramiento sin sujeto claro.',
              stretch_corrections: {},
              peak_corrections: {},
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.5-flash-lite',
            latencyMs: 200,
          }),
          { status: 200 }
        );
      })
    );

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'romanian_deadlift',
        exerciseName: 'Peso Muerto Rumano',
        targetMuscle: 'Glúteo Mayor',
        loadType: 'free_weight',
      },
      'test-invalid-frame',
      { range: { startTime: 0, endTime: 3 }, videoUrl: 'blob:fake-inv' }
    );

    expect(analyzeCount).toBe(2); // 1 initial + 1 automatic re-selection retry
    const stretchFrame = res.alignment_frames?.find((f) => f.id === 'stretch');
    expect(stretchFrame?.frame_valid).toBe(false);
    expect(stretchFrame?.angle_arcs).toEqual([]);
    expect(stretchFrame?.joint_overlay).toEqual({});
    expect(res.debug_pose_audit?.agent_self_corrected).toBe(true);
  });

  it('Camino A & blind auditor: literal towel/empty bench forces frame_valid=false, guided_machine hides 2D lever, oblique free_weight hides 2D lever', async () => {
    expect(classifyEquipmentType('row_machine', 'Technogym Row', 'machine')).toBe('guided_machine');
    expect(classifyEquipmentType('romanian_deadlift', 'Peso Muerto Rumano', 'free_weight')).toBe('free_weight');
    expect(classifyEquipmentType('triceps_extension', 'Extensión en Polea', 'cable')).toBe('cable_pulley');

    expect(computeMomentArm2dApplicable('guided_machine', 'pull', 'lateral')).toBe(false);
    expect(computeMomentArm2dApplicable('free_weight', 'hip_hinge', 'oblique')).toBe(false);
    expect(computeMomentArm2dApplicable('free_weight', 'hip_hinge', 'lateral')).toBe(true);
    expect(containsEmptySceneKeywords('banco vacío con toalla roja')).toBe(true);

    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildRdlFrames(45);
    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      hasPrimaryPerson: new Array(45).fill(true),
      lockedSide: 'right',
      delegateUsed: 'GPU',
      decoderMode: 'webcodecs_8fps',
      poseLatencyMs: 200,
    });
    mockBuildContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 4, 8, 12, 16, 20, 24, 28, 32, 36, 40, 44],
      tileTimestampsSec: [0, 0.27, 0.53, 0.8, 1.07, 1.33, 1.6, 1.87, 2.13, 2.4, 2.67, 2.93],
    });
    mockExtractTightGrid.mockResolvedValue({
      cleanHdBase64: 'ZmFrZV9oZA==',
      gridBase64: 'ZmFrZV9ncmlk',
      cropRect: { x: 0, y: 0, w: 1, h: 1 },
      mpWristCrop100: null,
      imgW: 720,
      imgH: 1280,
    });
    mockRenderCombinedSheet.mockResolvedValue('ZmFrZV9jb21iaW5lZA==');

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/v1/select-keyframes')) {
          return new Response(
            JSON.stringify({
              data: {
                scene_valid: true,
                stretch_tile_idx: 0,
                peak_tile_idx: 6,
                camera_view: 'oblique',
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 200,
            }),
            { status: 200 }
          );
        }
        if (url.endsWith('/v1/analyze-technique')) {
          return new Response(
            JSON.stringify({
              data: {
                facing_direction: 'left',
                occluded_parts: [],
                stretch_frame_valid: true,
                peak_frame_valid: true,
                phase_order_valid: true,
                visual_reasoning: 'RDL oblicuo.',
                stretch_anchors: { load_point: { x: 50, y: 50 } },
                peak_anchors: { load_point: { x: 50, y: 50 }, tension_minimal: true },
                angles: { stretch: { hip_angle: 75, knee_angle: 150 }, peak: { hip_angle: 175, knee_angle: 175 } },
                alignment_status: { stretch: 'optimal', peak: 'optimal' },
                clinical_notes: { stretch: 'OK', peak: 'OK' },
                primary_muscle: 'Glúteo Mayor',
                synergists: [],
                cues: [],
                moment_arm_applicable: true,
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 300,
            }),
            { status: 200 }
          );
        }
        // Even if booleans are true, literal description of "banco vacío con toalla roja" triggers frame_valid=false!
        return new Response(
          JSON.stringify({
            audit: { worker_version: 'v3-camino-a-auditor' },
            data: {
              stretch_literal_scene: 'Banco vacío con toalla roja encima.',
              peak_literal_scene: 'Atleta de pie con mancuernas.',
              under_stretch_markers: 'Toca la toalla roja.',
              under_peak_markers: 'Hombro y cadera reales.',
              athlete_clearly_performing_stretch: true,
              athlete_clearly_performing_peak: true,
              phases_distinct_and_correct: true,
              joints_on_real_anatomy: true,
              all_accurate: true,
              correction_note: 'Banco vacío detectado.',
              stretch_corrections: {},
              peak_corrections: {},
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3-flash',
            latencyMs: 250,
          }),
          { status: 200 }
        );
      })
    );

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'romanian_deadlift',
        exerciseName: 'Peso Muerto Rumano',
        targetMuscle: 'Glúteo Mayor',
        loadType: 'free_weight',
      },
      'test-blind-towel',
      { range: { startTime: 0, endTime: 3 }, videoUrl: 'blob:fake-towel' }
    );

    const stretchFrame = res.alignment_frames?.find((f) => f.id === 'stretch');
    expect(stretchFrame?.frame_valid).toBe(false);
    expect(stretchFrame?.angle_arcs).toEqual([]);
    expect(res.moment_arm_applicable).toBe(false); // oblique free_weight hides 2D lever
    expect(res.equipment_type).toBe('free_weight');
  });

  it('final-JPEG ObjectDetector barrier replaces empty stretch JPEG from buffer before calling /v1/analyze-technique', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildRdlFrames(45);
    const capturedFrames = frames.map((f, idx) => ({
      frameIdx: idx,
      timestampSec: f.timeSec,
      jpegBase64: idx === 15 ? 'EMPTY_JPEG' : 'VALID_PERSON_JPEG',
      width: 480,
      height: 720,
    }));

    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      hasPrimaryPerson: new Array(45).fill(true),
      capturedFrames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
      decoderMode: 'webcodecs_8fps',
      poseLatencyMs: 180,
    });
    mockBuildContactSheet.mockResolvedValue({
      contactSheetBase64: 'ZmFrZV9zaGVldA==',
      tileFrameIndices: [0, 4, 8, 12, 16, 20, 24, 28, 32, 36, 40, 44],
      tileTimestampsSec: [0, 0.27, 0.53, 0.8, 1.07, 1.33, 1.6, 1.87, 2.13, 2.4, 2.67, 2.93],
    });
    mockExtractTightGrid.mockImplementation(async (_url: string, absSec: number) => {
      const isInitialBad = Math.abs(absSec - frames[15].timeSec) < 0.05;
      return {
        cleanHdBase64: isInitialBad ? 'EMPTY_JPEG' : 'VALID_PERSON_JPEG',
        gridBase64: isInitialBad ? 'EMPTY_GRID' : 'VALID_PERSON_GRID',
        cropRect: { x: 0, y: 0, w: 1, h: 1 },
        mpWristCrop100: null,
        imgW: 480,
        imgH: 720,
      };
    });
    mockDetectPersonInImage.mockImplementation(async (b64: string) => b64 !== 'EMPTY_JPEG');
    mockRenderCombinedSheet.mockResolvedValue('ZmFrZV9jb21iaW5lZA==');

    let sentStretchGrid = '';
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/v1/select-keyframes')) {
          return new Response(
            JSON.stringify({
              data: {
                scene_valid: true,
                stretch_tile_idx: 4, // frame 16 (let's make tile 4 -> 15 via default or check)
                peak_tile_idx: 6,
                camera_view: 'lateral',
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 200,
            }),
            { status: 200 }
          );
        }
        if (url.endsWith('/v1/analyze-technique')) {
          const body = JSON.parse(String(init?.body || '{}'));
          sentStretchGrid = body.stretchGridBase64;
          return new Response(
            JSON.stringify({
              data: {
                facing_direction: 'left',
                occluded_parts: [],
                stretch_frame_valid: true,
                peak_frame_valid: true,
                phase_order_valid: true,
                visual_reasoning: 'Atleta visible.',
                stretch_anchors: { load_point: { x: 42, y: 66 }, hip_joint: { x: 70, y: 46 }, knee_joint: { x: 50, y: 70 } },
                peak_anchors: { load_point: { x: 49, y: 54 }, hip_joint: { x: 51, y: 48 }, knee_joint: { x: 50, y: 70 }, tension_minimal: true },
                angles: { stretch: { hip_angle: 75, knee_angle: 150 }, peak: { hip_angle: 175, knee_angle: 175 } },
                alignment_status: { stretch: 'optimal', peak: 'optimal' },
                clinical_notes: { stretch: 'OK', peak: 'OK' },
                primary_muscle: 'Glúteo Mayor',
                synergists: [],
                cues: [],
                moment_arm_applicable: true,
              },
              providerUsed: 'google_ai_studio',
              modelUsed: 'gemini-3.5-flash-lite',
              latencyMs: 250,
            }),
            { status: 200 }
          );
        }
        return new Response(
          JSON.stringify({
            audit: { worker_version: 'v3-camino-a-auditor' },
            data: {
              stretch_literal_scene: 'Atleta realizando RDL.',
              peak_literal_scene: 'Atleta erguido.',
              under_stretch_markers: 'Cadera y rodilla reales.',
              under_peak_markers: 'Hombro y cadera reales.',
              athlete_clearly_performing_stretch: true,
              athlete_clearly_performing_peak: true,
              phases_distinct_and_correct: true,
              joints_on_real_anatomy: true,
              all_accurate: true,
              correction_note: '',
              stretch_corrections: {},
              peak_corrections: {},
            },
            providerUsed: 'google_ai_studio',
            modelUsed: 'gemini-3.6-flash',
            latencyMs: 200,
          }),
          { status: 200 }
        );
      })
    );

    const res = await runHybridVideoAnalysis(
      new Blob(['fake'], { type: 'video/mp4' }),
      {
        exerciseType: 'romanian_deadlift',
        exerciseName: 'Peso Muerto Rumano',
        targetMuscle: 'Glúteo Mayor',
        loadType: 'free_weight',
      },
      'test-barrier-jpeg',
      { range: { startTime: 0, endTime: 3 }, videoUrl: 'blob:fake-barrier' }
    );

    expect(sentStretchGrid).toBe('VALID_PERSON_GRID');
    expect(res.alignment_frames?.[0]?.snapshot_b64).toBe('VALID_PERSON_JPEG');
    // Reset mockDetectPersonInImage back to true for any subsequent tests
    mockDetectPersonInImage.mockImplementation(async () => true);
  });

  it('enforceLateralRaisePhaseSeparation fixes collapsed elbow_y phases and enforceMinimumPhaseSeparation guarantees >= 0.45s gap', () => {
    const mkFrame = (t: number, elbowY: number): PoseLandmarkFrame => ({
      timeSec: t,
      personPresent: true,
      lockedSide: 'right',
      joints: {
        shoulder: { x: 0.5, y: 0.3, score: 0.95 },
        elbow: { x: 0.55, y: elbowY, score: 0.95 },
        wrist: { x: 0.6, y: elbowY + 0.1, score: 0.95 },
        hip: { x: 0.5, y: 0.6, score: 0.95 },
        knee: { x: 0.5, y: 0.8, score: 0.95 },
        ankle: { x: 0.5, y: 0.95, score: 0.95 },
      },
    });

    const latFrames: PoseLandmarkFrame[] = [
      mkFrame(0.0, 0.52), // arms down -> max elbow.y (stretch)
      mkFrame(0.5, 0.40),
      mkFrame(1.0, 0.28), // arms up -> min elbow.y (peak)
      mkFrame(1.5, 0.50),
    ];

    const latFixed = enforceLateralRaisePhaseSeparation(latFrames, 0, 0, 0, 3);
    expect(latFixed.corrected).toBe(true);
    expect(latFixed.stretchIdx).toBe(0);
    expect(latFixed.peakIdx).toBe(2);

    const timestamps = [0.0, 0.2, 0.5, 0.9, 1.4];
    const sepFrames = timestamps.map((t) => mkFrame(t, 0.45));
    const sepFixed = enforceMinimumPhaseSeparation(sepFrames, timestamps, 0, 1, 0, 4, 0.45);
    expect(sepFixed.corrected).toBe(true);
    expect(Math.abs(timestamps[sepFixed.peakIdx] - timestamps[sepFixed.stretchIdx])).toBeGreaterThanOrEqual(0.45);
  });

  it('rejects hip/knee outside personBBox, avoids false empty-scene on respaldo with athlete present, and auto-selects Estiramiento for cable_pulley when d_stretch > d_peak * 1.25', () => {
    const frameWithFloorOutlier: PoseLandmarkFrame = {
      timeSec: 1.0,
      personPresent: true,
      lockedSide: 'right',
      joints: {
        shoulder: { x: 0.35, y: 0.45, score: 0.90 },
        elbow: { x: 0.40, y: 0.50, score: 0.85 },
        wrist: { x: 0.45, y: 0.50, score: 0.85 },
        hip: { x: 0.48, y: 0.92, score: 0.88 }, // Outlier on the floor below yMax=0.65!
        knee: { x: 0.65, y: 0.95, score: 0.88 }, // Outlier on the floor below yMax=0.65!
        ankle: { x: 0.68, y: 0.62, score: 0.90 },
      },
    };
    const vlmAnchors = {
      load_point: { x: 480, y: 500 },
      shoulder_joint: { x: 350, y: 450 },
      hip_joint: { x: 480, y: 520 },
      knee_joint: { x: 650, y: 540 },
      ankle_joint: { x: 680, y: 620 },
    };
    const personBBox = { xMin: 0.25, yMin: 0.35, xMax: 0.78, yMax: 0.65 };

    const overlay = mergeVerifiedVlmOverlay1000(frameWithFloorOutlier, vlmAnchors, false, personBBox);
    expect(overlay.hip[1]).toBe(520);
    expect(overlay.knee[1]).toBe(540);
    expect(overlay.hip[1]).toBeLessThanOrEqual(700);
    expect(overlay.knee[1]).toBeLessThanOrEqual(700);

    expect(
      containsEmptySceneKeywords('Atleta apoyado en el respaldo de la máquina de hip thrust')
    ).toBe(false);

    expect(
      computeRecommendedPulleyResistanceProfile({
        equipmentType: 'cable_pulley',
        momentArmApplicable: true,
        dStretchPx: 260,
        dPeakPx: 140,
      })
    ).toBe('stretched');
    expect(
      computeRecommendedPulleyResistanceProfile({
        equipmentType: 'cable_pulley',
        momentArmApplicable: true,
        dStretchPx: 120,
        dPeakPx: 220,
      })
    ).toBe('shortened');
    expect(
      computeRecommendedPulleyResistanceProfile({
        equipmentType: 'cable_pulley',
        momentArmApplicable: true,
        dStretchPx: 180,
        dPeakPx: 170,
      })
    ).toBe('mid');
  });
});
