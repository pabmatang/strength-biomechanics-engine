import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PoseLandmarkFrame } from '../services/localRepCounter';

const {
  mockRunLocalPoseExtraction,
  mockBuildContactSheet,
  mockExtractTightGrid,
  mockRenderVerification,
} = vi.hoisted(() => ({
  mockRunLocalPoseExtraction: vi.fn(),
  mockBuildContactSheet: vi.fn(),
  mockExtractTightGrid: vi.fn(),
  mockRenderVerification: vi.fn(),
}));

vi.mock('../services/localPoseEngine', () => ({
  runLocalPoseExtraction: mockRunLocalPoseExtraction,
}));

vi.mock('../services/visualAgentCanvas', async () => {
  const actual = await vi.importActual<typeof import('../services/visualAgentCanvas')>(
    '../services/visualAgentCanvas'
  );
  return {
    ...actual,
    buildContactSheet: mockBuildContactSheet,
    extractTightCroppedGridFrame: mockExtractTightGrid,
    renderVerificationImage: mockRenderVerification,
  };
});

import { runHybridVideoAnalysis } from '../services/videoAnalysisClient';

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

describe('videoAnalysisClient (Draw -> Look -> Fix Visual Agent)', () => {
  it('clean case: skips /v1/verify-anchors (only 2 Worker calls) and returns qualitative levels', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildRdlFrames(60);
    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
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
    });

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
                hip_joint: { x: 72, y: 46 },
                knee_joint: { x: 50, y: 70 },
                tension_minimal: false,
              },
              peak_anchors: {
                load_point: { x: 49, y: 54 },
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

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(res.debug_pose_audit?.agent_self_corrected).toBe(false);
    expect(res.radiography?.stretch_lever_pct?.label).toContain('Demanda de Cadera: Muy Alta');
  });

  it('self-verification case: bad hip_joint (d_hip < d_knee) triggers exactly 1 /v1/verify-anchors call', async () => {
    vi.stubEnv('VITE_ANALYSIS_ENGINE', 'edge_vlm');
    vi.stubEnv('VITE_VLM_WORKER_URL', 'https://mia-vlm.example.workers.dev');

    const frames = buildRdlFrames(60);
    mockRunLocalPoseExtraction.mockResolvedValue({
      frames,
      lockedSide: 'right',
      delegateUsed: 'GPU',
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
      mpWristCrop100: { x: 42, y: 66 },
    });
    mockRenderVerification.mockResolvedValue('ZmFrZV9hbm5vdGF0ZWQ=');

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
              facing_direction: 'left',
              occluded_parts: [],
              visual_reasoning: 'Error inicial: hip sobre el codo.',
              stretch_anchors: {
                load_point: { x: 42, y: 66 },
                hip_joint: { x: 44, y: 46 }, // d_hip=2 < d_knee=8!
                knee_joint: { x: 50, y: 70 },
                tension_minimal: false,
              },
              peak_anchors: {
                load_point: { x: 49, y: 54 },
                hip_joint: { x: 51, y: 48 },
                knee_joint: { x: 50, y: 70 },
                tension_minimal: true,
              },
              angles: {
                stretch: { hip_angle: 68, knee_angle: 162 },
                peak: { hip_angle: 176, knee_angle: 174 },
              },
              alignment_status: { stretch: 'optimal', peak: 'optimal' },
              clinical_notes: { stretch: 'OK', peak: 'OK' },
              primary_muscle: 'Isquiosurales (Femoral)',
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
              needs_correction: true,
              correction_note: 'Cadera movida al trocánter posterior X=70.',
              corrected_anchors: {
                load_point: { x: 42, y: 66 },
                hip_joint: { x: 70, y: 46 },
                knee_joint: { x: 50, y: 70 },
              },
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
        exerciseType: 'romanian_deadlift',
        exerciseName: 'Peso Muerto Rumano',
        targetMuscle: 'Isquiosurales (Femoral)',
        loadType: 'free_weight',
      },
      'test-verify-rdl',
      { range: { startTime: 0, endTime: 4 }, videoUrl: 'blob:fake-rdl-v' }
    );

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(mockRenderVerification).toHaveBeenCalledTimes(1);
    expect(res.debug_pose_audit?.agent_self_corrected).toBe(true);
    expect(res.radiography?.stretch_lever_anchors?.hip_joint?.x).toBe(700);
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
    });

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
});
