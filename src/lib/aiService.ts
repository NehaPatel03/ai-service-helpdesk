/**
 * Server-side helper for calling the FastAPI AI service from Next.js route handlers.
 */

export const AI_SERVICE_URL = process.env.AI_SERVICE_URL || 'http://127.0.0.1:8000';

export class AIServiceError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

/** Fetches JSON from the AI service, raising AIServiceError with the service's status/detail. */
export async function aiServiceFetch<T>(path: string, init?: RequestInit, timeoutMs = 15000): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${AI_SERVICE_URL}${path}`, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
      signal: AbortSignal.timeout(timeoutMs),
      cache: 'no-store',
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    throw new AIServiceError(`AI service unreachable: ${message}`, 503);
  }
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = body && typeof body === 'object' && 'detail' in body ? String((body as { detail: unknown }).detail) : res.statusText;
    throw new AIServiceError(detail, res.status);
  }
  return body as T;
}

export function errorStatus(err: unknown): number {
  return err instanceof AIServiceError ? err.status : 500;
}

export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : 'Unexpected error';
}
