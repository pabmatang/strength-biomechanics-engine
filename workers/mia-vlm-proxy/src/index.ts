import { z } from 'zod';
import { buildKeyframeSelectionPrompt, buildTechniqueAuditPrompt } from './prompts';
import { callVlmWithFallback, type RouterEnv } from './router';
import {
  applyClinicalRulesPostProcess,
  KeyframeSelectionSchema,
  TechniqueAuditSchema,
} from './schemas';

export interface Env extends RouterEnv {
  MIA_CLIENT_TOKEN?: string;
  ALLOWED_ORIGINS?: string;
}

const SelectKeyframesRequestSchema = z.object({
  exerciseName: z.string().min(1),
  exerciseType: z.string().default('general'),
  contactSheetBase64: z.string().min(32),
  tileTimestampsSec: z.array(z.number()).length(12),
});

const AnalyzeTechniqueRequestSchema = z.object({
  exerciseName: z.string().min(1),
  exerciseType: z.string().default('general'),
  cameraView: z.string().default('lateral'),
  stretchTimeSec: z.number().min(0),
  peakTimeSec: z.number().min(0),
  stretchFrameBase64: z.string().min(32),
  peakFrameBase64: z.string().min(32),
  localSummary: z.string().optional(),
});

function buildCorsHeaders(request: Request, env: Env): Record<string, string> {
  const origin = request.headers.get('Origin') || '*';
  const allowed = (env.ALLOWED_ORIGINS || '*').split(',').map((s) => s.trim());
  const allowOrigin =
    allowed.includes('*') || allowed.includes(origin) ? origin : allowed[0] || '*';

  return {
    'Access-Control-Allow-Origin': allowOrigin,
    'Access-Control-Allow-Methods': 'POST, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type, X-MIA-Token, Authorization',
    'Access-Control-Max-Age': '86400',
  };
}

function jsonResponse(
  body: unknown,
  status: number,
  corsHeaders: Record<string, string>
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json',
      ...corsHeaders,
    },
  });
}

function verifyClientToken(request: Request, env: Env): boolean {
  const expected = env.MIA_CLIENT_TOKEN?.trim();
  if (!expected) return true;
  const provided = request.headers.get('X-MIA-Token')?.trim();
  return provided === expected;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const corsHeaders = buildCorsHeaders(request, env);

    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: corsHeaders });
    }

    if (request.method !== 'POST') {
      return jsonResponse({ error: 'Method not allowed' }, 405, corsHeaders);
    }

    if (!verifyClientToken(request, env)) {
      return jsonResponse({ error: 'Unauthorized: invalid X-MIA-Token' }, 401, corsHeaders);
    }

    const url = new URL(request.url);

    try {
      const body = await request.json();

      if (url.pathname === '/v1/select-keyframes') {
        const reqData = SelectKeyframesRequestSchema.parse(body);
        const prompt = buildKeyframeSelectionPrompt(
          reqData.exerciseName,
          reqData.exerciseType,
          reqData.tileTimestampsSec
        );
        const result = await callVlmWithFallback({
          env,
          prompt,
          imagesBase64: [reqData.contactSheetBase64],
          schema: KeyframeSelectionSchema,
        });
        return jsonResponse(result, 200, corsHeaders);
      }

      if (url.pathname === '/v1/analyze-technique') {
        const reqData = AnalyzeTechniqueRequestSchema.parse(body);
        const prompt = buildTechniqueAuditPrompt({
          exerciseName: reqData.exerciseName,
          exerciseType: reqData.exerciseType,
          cameraView: reqData.cameraView,
          stretchTimeSec: reqData.stretchTimeSec,
          peakTimeSec: reqData.peakTimeSec,
          localSummary: reqData.localSummary,
        });
        const result = await callVlmWithFallback({
          env,
          prompt,
          imagesBase64: [reqData.stretchFrameBase64, reqData.peakFrameBase64],
          schema: TechniqueAuditSchema,
        });

        const postProcessed = applyClinicalRulesPostProcess(
          result.data,
          reqData.exerciseType,
          reqData.exerciseName
        );

        return jsonResponse(
          {
            ...result,
            data: postProcessed,
          },
          200,
          corsHeaders
        );
      }

      return jsonResponse({ error: 'Not found' }, 404, corsHeaders);
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Bad request';
      const status = message.includes('All VLM providers failed') ? 502 : 400;
      return jsonResponse({ error: message }, status, corsHeaders);
    }
  },
};
