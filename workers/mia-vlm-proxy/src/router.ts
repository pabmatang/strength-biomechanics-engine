import type { ZodType, ZodTypeDef } from 'zod';

export interface WorkersAiBinding {
  run(model: string, input: Record<string, unknown>): Promise<unknown>;
}

export interface RouterEnv {
  PRIMARY_VLM_BASE_URL?: string;
  PRIMARY_VLM_API_KEY?: string;
  PRIMARY_VLM_MODEL?: string;
  GEMINI_API_KEY?: string;
  GEMINI_MODELS?: string;
  FAST_GEMINI_MODELS?: string;
  AUDITOR_GEMINI_MODELS?: string;
  OPENROUTER_API_KEY?: string;
  CF_VLM_MODEL?: string;
  AI?: WorkersAiBinding;
}

export interface VlmCallSuccess<T> {
  data: T;
  providerUsed: string;
  modelUsed: string;
  latencyMs: number;
  fallbackChainErrors: string[];
}

interface ProviderSpec {
  provider: string;
  model: string;
  invoke: (signal: AbortSignal) => Promise<{ rawText: string; status?: number }>;
}

const REQUEST_TIMEOUT_MS = 7_000;
const COOLDOWN_MS = 60_000;
const modelCooldownMap = new Map<string, number>();

export function clearModelCooldownsForTests(): void {
  modelCooldownMap.clear();
}

function isModelInCooldown(key: string, now: number = Date.now()): boolean {
  const until = modelCooldownMap.get(key);
  if (!until) return false;
  if (now >= until) {
    modelCooldownMap.delete(key);
    return false;
  }
  return true;
}

function markModelCooldown(key: string, err: unknown, now: number = Date.now()): void {
  const status = (err as { status?: number })?.status;
  const msg = err instanceof Error ? err.message : String(err);
  if (
    status === 429 ||
    status === 503 ||
    status === 404 ||
    msg.includes('HTTP 429') ||
    msg.includes('HTTP 503') ||
    msg.includes('HTTP 404')
  ) {
    modelCooldownMap.set(key, now + COOLDOWN_MS);
  }
}

export function extractJsonFromText(rawText: string): unknown {
  const trimmed = (rawText || '').trim();
  if (!trimmed) {
    throw new Error('Empty VLM response');
  }

  // Strip optional markdown code fences
  const fenceMatch = trimmed.match(/```(?:json)?\s*([\s\S]*?)\s*```/i);
  const candidate = fenceMatch ? fenceMatch[1].trim() : trimmed;

  const tryParse = (s: string) => {
    try {
      return JSON.parse(s);
    } catch {
      const cleaned = s.replace(/,\s*([}\]])/g, '$1');
      return JSON.parse(cleaned);
    }
  };

  try {
    return tryParse(candidate);
  } catch {
    const firstBrace = candidate.indexOf('{');
    const lastBrace = candidate.lastIndexOf('}');
    if (firstBrace !== -1 && lastBrace > firstBrace) {
      return tryParse(candidate.slice(firstBrace, lastBrace + 1));
    }
    throw new Error('Invalid JSON payload from VLM');
  }
}

export function stripDataUriPrefix(b64: string): { mimeType: string; data: string } {
  const trimmed = (b64 || '').trim();
  const match = trimmed.match(/^data:(image\/[a-zA-Z0-9+.-]+);base64,([\s\S]*)$/i);
  if (match) {
    return {
      mimeType: match[1].toLowerCase(),
      data: match[2].replace(/\s+/g, ''),
    };
  }
  return { mimeType: 'image/jpeg', data: trimmed.replace(/\s+/g, '') };
}

function toDataUrl(b64: string): string {
  const { mimeType, data } = stripDataUriPrefix(b64);
  return `data:${mimeType};base64,${data}`;
}

async function callOpenAiCompat(
  baseUrl: string,
  apiKey: string,
  model: string,
  prompt: string,
  imagesBase64: string[],
  signal: AbortSignal,
  extraHeaders?: Record<string, string>
): Promise<{ rawText: string; status: number }> {
  const url = `${baseUrl.replace(/\/+$/, '')}/chat/completions`;
  const content: Array<Record<string, unknown>> = [{ type: 'text', text: prompt }];
  for (const img of imagesBase64) {
    content.push({
      type: 'image_url',
      image_url: { url: toDataUrl(img) },
    });
  }

  const resp = await fetch(url, {
    method: 'POST',
    signal,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${apiKey}`,
      ...(extraHeaders || {}),
    },
    body: JSON.stringify({
      model,
      temperature: 0.1,
      response_format: { type: 'json_object' },
      messages: [{ role: 'user', content }],
    }),
  });

  if (!resp.ok) {
    const errText = await resp.text().catch(() => '');
    const err = new Error(`HTTP ${resp.status}: ${errText.slice(0, 220)}`);
    (err as Error & { status?: number }).status = resp.status;
    throw err;
  }

  const json = (await resp.json()) as {
    choices?: Array<{ message?: { content?: string } }>;
  };
  const rawText = json?.choices?.[0]?.message?.content ?? '';
  return { rawText, status: resp.status };
}

async function callGoogleAiStudio(
  apiKey: string,
  model: string,
  prompt: string,
  imagesBase64: string[],
  signal: AbortSignal,
  role: 'fast' | 'auditor' = 'fast'
): Promise<{ rawText: string; status: number }> {
  const cleanModel = model.replace(/^models\//, '');
  const url = `https://generativelanguage.googleapis.com/v1beta/models/${cleanModel}:generateContent?key=${encodeURIComponent(apiKey)}`;

  const parts: Array<Record<string, unknown>> = [{ text: prompt }];
  for (const img of imagesBase64) {
    const { mimeType, data } = stripDataUriPrefix(img);
    if (!data || data.length < 4) {
      throw new Error(`Invalid input image: mime=${mimeType}, bytes=${data.length}`);
    }
    parts.push({
      inline_data: {
        mime_type: mimeType,
        data,
      },
    });
  }

  const resp = await fetch(url, {
    method: 'POST',
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      contents: [{ parts }],
      generationConfig: {
        temperature: 0.1,
        responseMimeType: 'application/json',
        ...(role === 'auditor' ? { maxOutputTokens: 512 } : {}),
        ...(role === 'auditor' && cleanModel.includes('gemini-3')
          ? { thinkingConfig: { thinkingBudget: 0 } }
          : {}),
      },
    }),
  });

  if (!resp.ok) {
    const errText = await resp.text().catch(() => '');
    const err = new Error(`HTTP ${resp.status}: ${errText.slice(0, 220)}`);
    (err as Error & { status?: number }).status = resp.status;
    throw err;
  }

  const json = (await resp.json()) as {
    candidates?: Array<{ content?: { parts?: Array<{ text?: string }> } }>;
  };
  const rawText =
    json?.candidates?.[0]?.content?.parts?.map((p) => p.text || '').join('') ?? '';
  return { rawText, status: resp.status };
}

async function callCloudflareWorkersAi(
  ai: WorkersAiBinding,
  model: string,
  prompt: string,
  imagesBase64: string[]
): Promise<{ rawText: string }> {
  const imageUrls = imagesBase64.map((img) => toDataUrl(img));
  const payload: Record<string, unknown> = {
    messages: [
      {
        role: 'user',
        content: [
          { type: 'text', text: prompt },
          ...imageUrls.map((url) => ({ type: 'image_url', image_url: { url } })),
        ],
      },
    ],
    max_tokens: 1800,
    temperature: 0.1,
    response_format: { type: 'json_object' },
  };

  const out = (await ai.run(model, payload)) as {
    response?: unknown;
    choices?: Array<{ message?: { content?: unknown } }>;
  };
  const candidate = out?.response ?? out?.choices?.[0]?.message?.content ?? out ?? '';
  const rawText = typeof candidate === 'string' ? candidate : JSON.stringify(candidate);
  return { rawText };
}

function shouldCascadeError(err: unknown): boolean {
  const status = (err as { status?: number })?.status;
  if (status === 429 || status === 404 || (typeof status === 'number' && status >= 500)) {
    return true;
  }
  const msg = err instanceof Error ? err.message : String(err);
  if (
    msg.includes('AbortError') ||
    msg.includes('timeout') ||
    msg.includes('Invalid JSON') ||
    msg.includes('Empty VLM') ||
    msg.includes('HTTP 429') ||
    msg.includes('HTTP 5') ||
    msg.includes('HTTP 404') ||
    msg.includes('ZodError') ||
    err?.constructor?.name === 'ZodError'
  ) {
    return true;
  }
  // Network fetch failures or schema failures also cascade to next provider
  return true;
}

export async function callVlmWithFallback<T>(options: {
  env: RouterEnv;
  prompt: string;
  imagesBase64: string[];
  schema: ZodType<T, ZodTypeDef, unknown>;
  timeoutMs?: number;
  role?: 'fast' | 'auditor';
}): Promise<VlmCallSuccess<T>> {
  const { env, prompt, imagesBase64, schema, timeoutMs = REQUEST_TIMEOUT_MS, role = 'fast' } = options;
  const startedAt = Date.now();
  const fallbackChainErrors: string[] = [];

  const chain: ProviderSpec[] = [];

  // 1. Primary OpenAI-compatible VLM (optional, e.g. Groq / Cerebras / self-hosted)
  if (env.PRIMARY_VLM_BASE_URL && env.PRIMARY_VLM_API_KEY) {
    const model = env.PRIMARY_VLM_MODEL || 'llama-3.2-11b-vision-instruct';
    chain.push({
      provider: 'primary_openai_compat',
      model,
      invoke: (signal) =>
        callOpenAiCompat(
          env.PRIMARY_VLM_BASE_URL!,
          env.PRIMARY_VLM_API_KEY!,
          model,
          prompt,
          imagesBase64,
          signal
        ),
    });
  }

  // 2. Google AI Studio (NEVER *-image models; separate fast vs auditor cascades)
  if (env.GEMINI_API_KEY) {
    const rawModels =
      role === 'auditor'
        ? env.AUDITOR_GEMINI_MODELS ||
          'gemini-3.6-flash,gemini-3.1-flash-lite,gemini-3.5-flash-lite'
        : env.FAST_GEMINI_MODELS ||
          env.GEMINI_MODELS ||
          'gemini-3.5-flash-lite,gemini-3.1-flash-lite';
    const parsedModels = rawModels
      .split(',')
      .map((m) => m.trim())
      .filter((m) => m.length > 0 && !m.includes('-image'));
    const safetyTail =
      role === 'auditor'
        ? ['gemini-3.1-flash-lite', 'gemini-3.5-flash-lite']
        : ['gemini-2.5-flash-lite', 'gemini-2.5-flash', 'gemini-2.0-flash'];
    const geminiChain = Array.from(new Set([...parsedModels, ...safetyTail]));

    for (const geminiModel of geminiChain) {
      chain.push({
        provider: 'google_ai_studio',
        model: geminiModel,
        invoke: (signal) =>
          callGoogleAiStudio(
            env.GEMINI_API_KEY!,
            geminiModel,
            prompt,
            imagesBase64,
            signal,
            role
          ),
      });
    }
  }

  // 3. OpenRouter Free VLM
  if (env.OPENROUTER_API_KEY) {
    const orModel = 'google/gemma-4-31b-it:free';
    chain.push({
      provider: 'openrouter',
      model: orModel,
      invoke: (signal) =>
        callOpenAiCompat(
          'https://openrouter.ai/api/v1',
          env.OPENROUTER_API_KEY!,
          orModel,
          prompt,
          imagesBase64,
          signal,
          { 'HTTP-Referer': 'https://mia-biomechanics.app', 'X-Title': 'MIA Biomechanics' }
        ),
    });
  }

  // 4. Cloudflare Workers AI Edge Fallback
  if (env.AI) {
    const cfModel = env.CF_VLM_MODEL || '@cf/meta/llama-4-scout-17b-16e-instruct';
    chain.push({
      provider: 'cloudflare_workers_ai',
      model: cfModel,
      invoke: async () => callCloudflareWorkersAi(env.AI!, cfModel, prompt, imagesBase64),
    });
  }

  if (chain.length === 0) {
    throw new Error('No VLM providers configured in Worker environment');
  }

  for (const step of chain) {
    const cooldownKey = `${step.provider}/${step.model}`;
    if (isModelInCooldown(cooldownKey)) {
      fallbackChainErrors.push(`${cooldownKey}: skipped (60s cooldown)`);
      continue;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(new Error('VLM request timeout')), timeoutMs);
    try {
      const { rawText } = await step.invoke(controller.signal);
      const parsedJson = extractJsonFromText(rawText);
      const validated = schema.parse(parsedJson);
      return {
        data: validated,
        providerUsed: step.provider,
        modelUsed: step.model,
        latencyMs: Date.now() - startedAt,
        fallbackChainErrors,
      };
    } catch (err) {
      markModelCooldown(cooldownKey, err);
      const msg = err instanceof Error ? err.message : String(err);
      fallbackChainErrors.push(`${cooldownKey}: ${msg}`);
      if (!shouldCascadeError(err)) {
        throw err;
      }
    } finally {
      clearTimeout(timer);
    }
  }

  throw new Error(`All VLM providers failed: ${fallbackChainErrors.join(' | ')}`);
}
