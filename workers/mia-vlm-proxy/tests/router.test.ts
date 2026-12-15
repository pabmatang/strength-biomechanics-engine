import { afterEach, describe, expect, it, vi } from 'vitest';
import { callVlmWithFallback, type RouterEnv } from '../src/router';
import {
  applyClinicalRulesPostProcess,
  KeyframeSelectionSchema,
  TechniqueAuditSchema,
  type TechniqueAudit,
} from '../src/schemas';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('VLM multi-provider cascade router', () => {
  it('cascades on 429 from gemini-3.5-flash-lite -> gemini-3.1-flash-lite -> openrouter -> cloudflare_workers_ai', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('gemini-3.5-flash-lite')) {
        return new Response('Rate limited', { status: 429 });
      }
      if (url.includes('gemini-3.1-flash-lite')) {
        return new Response('Rate limited', { status: 429 });
      }
      if (url.includes('gemini-2.5-flash-lite')) {
        return new Response('Rate limited', { status: 429 });
      }
      if (url.includes('gemini-2.5-flash') || url.includes('gemini-2.0-flash')) {
        return new Response('Rate limited', { status: 429 });
      }
      if (url.includes('openrouter.ai')) {
        return new Response('Upstream busy', { status: 503 });
      }
      return new Response('Unexpected URL', { status: 500 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const aiRunMock = vi.fn(async () => ({
      response: JSON.stringify({
        scene_valid: true,
        invalid_reason: null,
        stretch_tile_idx: 3,
        peak_tile_idx: 7,
        camera_view: 'lateral',
      }),
    }));

    const env: RouterEnv = {
      GEMINI_API_KEY: 'test-gemini',
      OPENROUTER_API_KEY: 'test-or',
      AI: { run: aiRunMock },
    };

    const res = await callVlmWithFallback({
      env,
      prompt: 'Select keyframes',
      imagesBase64: ['ZmFrZQ=='],
      schema: KeyframeSelectionSchema,
    });

    expect(res.providerUsed).toBe('cloudflare_workers_ai');
    expect(res.data.stretch_tile_idx).toBe(3);
    expect(res.data.peak_tile_idx).toBe(7);
    expect(res.fallbackChainErrors).toHaveLength(6);
    expect(fetchMock).toHaveBeenCalledTimes(6);
    expect(aiRunMock).toHaveBeenCalledTimes(1);
  });

  it('jumps on invalid JSON from Gemini 3.5 to Gemini 3.1', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('gemini-3.5-flash-lite')) {
        return new Response(
          JSON.stringify({
            candidates: [{ content: { parts: [{ text: 'not valid json at all' }] } }],
          }),
          { status: 200 }
        );
      }
      if (url.includes('gemini-3.1-flash-lite')) {
        return new Response(
          JSON.stringify({
            candidates: [
              {
                content: {
                  parts: [
                    {
                      text: JSON.stringify({
                        scene_valid: true,
                        invalid_reason: null,
                        stretch_tile_idx: 2,
                        peak_tile_idx: 8,
                        camera_view: 'oblique',
                      }),
                    },
                  ],
                },
              },
            ],
          }),
          { status: 200 }
        );
      }
      return new Response('Err', { status: 500 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const res = await callVlmWithFallback({
      env: { GEMINI_API_KEY: 'test-key' },
      prompt: 'Select keyframes',
      imagesBase64: ['ZmFrZQ=='],
      schema: KeyframeSelectionSchema,
    });

    expect(res.providerUsed).toBe('google_ai_studio');
    expect(res.modelUsed).toBe('gemini-3.1-flash-lite');
    expect(res.fallbackChainErrors).toHaveLength(1);
  });
});

function makeBaseTechniqueAudit(overrides?: Partial<TechniqueAudit>): TechniqueAudit {
  return TechniqueAuditSchema.parse({
    detected_equipment: 'barra',
    knee_angle_bottom: 165,
    knee_angle_lockout: 175,
    stretch_alignment: {
      status: 'optimal',
      elbow_angle: null,
      shoulder_abduction: null,
      hip_angle: 70,
      knee_angle: 165,
      torso_inclination: 80,
      narrow_grip_detected: false,
      clinical_note: 'Buena bisagra.',
    },
    peak_alignment: {
      status: 'optimal',
      elbow_angle: null,
      shoulder_abduction: null,
      hip_angle: 175,
      knee_angle: 175,
      torso_inclination: 3,
      narrow_grip_detected: false,
      clinical_note: 'Bloqueo limpio.',
    },
    stretch_lever: {
      load_point: { x: 460, y: 640 },
      hip_joint: { x: 600, y: 500 },
      knee_joint: { x: 510, y: 710 },
      tension_minimal: false,
      moment_arm_split: [
        { label: 'Cadera', pct: 70 },
        { label: 'Rodilla', pct: 30 },
      ],
    },
    peak_lever: {
      load_point: { x: 510, y: 540 },
      hip_joint: { x: 530, y: 500 },
      knee_joint: { x: 525, y: 710 },
      tension_minimal: true,
      moment_arm_split: [
        { label: 'Cadera', pct: 55 },
        { label: 'Rodilla', pct: 45 },
      ],
    },
    primary_muscle: 'Isquiosurales (Femoral)',
    limiting_factor_reason: 'Limitado por flexión de cadera.',
    synergists: [
      { muscle_name: 'Isquiosurales (Femoral)', effective_set_credit: 0.4 },
      { muscle_name: 'Glúteo Mayor', effective_set_credit: 0.45 },
    ],
    actionable_adjustments: ['Mantén barra pegada.'],
    technique_cues: [],
    ...overrides,
  });
}

describe('applyClinicalRulesPostProcess', () => {
  it('sets Glúteo Mayor for RDL at 140° knee_angle_bottom and Isquiosurales at 165°, deduping synergists', () => {
    const rdl140 = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({ knee_angle_bottom: 140 }),
      'romanian_deadlift',
      'Peso Muerto Rumano'
    );
    expect(rdl140.moment_arm_applicable).toBe(true);
    expect(rdl140.primary_muscle).toBe('Glúteo Mayor');
    expect(rdl140.synergists.some((s) => s.muscle_name.toLowerCase().includes('glúteo'))).toBe(false);

    const rdl165 = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({ knee_angle_bottom: 165 }),
      'romanian_deadlift',
      'Peso Muerto Rumano'
    );
    expect(rdl165.primary_muscle).toBe('Isquiosurales (Femoral)');
    expect(rdl165.synergists.some((s) => s.muscle_name.toLowerCase().includes('isquios'))).toBe(false);
  });

  it('sets moment_arm_applicable=false and knee-angle rules for Hip Thrust', () => {
    const htClosed = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({ knee_angle_lockout: 76 }),
      'hip_thrust',
      'Hip Thrust en Barra'
    );
    expect(htClosed.moment_arm_applicable).toBe(false);
    expect(htClosed.primary_muscle).toBe('Glúteo Mayor');
    expect(htClosed.peak_alignment.status).toBe('caution');
    expect(htClosed.peak_lever.tension_minimal).toBe(false);
    expect(htClosed.synergists.find((s) => s.muscle_name.includes('Cuádriceps'))?.effective_set_credit).toBe(0.5);

    const htOptimal = applyClinicalRulesPostProcess(
      makeBaseTechniqueAudit({ knee_angle_lockout: 90 }),
      'hip_thrust',
      'Hip Thrust en Barra'
    );
    expect(htOptimal.peak_alignment.status).toBe('optimal');
  });
});
