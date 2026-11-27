/**
 * Gemini models used by the web app's own Gemini calls (chat assistant, offline fallback
 * analysis). Same settings and defaults as the AI service (ai-service/app/config.py):
 * GEMINI_MODEL first, then GEMINI_FALLBACK_MODELS in order.
 */
export function geminiModels(): string[] {
  const primary = process.env.GEMINI_MODEL || 'gemini-3.5-flash-lite';
  const fallbacks = (process.env.GEMINI_FALLBACK_MODELS ?? 'gemini-3.1-flash-lite,gemini-3.8-flash')
    .split(',')
    .map((m) => m.trim())
    .filter(Boolean);
  return [...new Set([primary, ...fallbacks])];
}

export function describeError(err: unknown): string {
  return (err instanceof Error ? err.message : String(err)).slice(0, 200);
}
