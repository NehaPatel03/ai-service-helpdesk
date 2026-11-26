/**
 * Minimal in-memory sliding-window rate limiter for Next.js route handlers.
 * Per server instance (fine for a single web service; use a shared store when scaling out).
 */
import { NextResponse } from 'next/server';

const hits = new Map<string, number[]>();

export function clientIp(request: Request): string {
  const forwarded = request.headers.get('x-forwarded-for');
  if (forwarded) return forwarded.split(',')[0].trim();
  return request.headers.get('x-real-ip') || 'local';
}

/**
 * Returns a 429 response if `key` exceeded `limit` requests in the last `windowMs`,
 * otherwise records the hit and returns null.
 */
export function rateLimit(request: Request, bucket: string, limit: number, windowMs = 60_000): NextResponse | null {
  if (limit <= 0) return null;
  const key = `${bucket}:${clientIp(request)}`;
  const now = Date.now();
  const recent = (hits.get(key) || []).filter((t) => now - t < windowMs);
  if (recent.length >= limit) {
    const retryAfter = Math.max(1, Math.ceil((windowMs - (now - recent[0])) / 1000));
    hits.set(key, recent);
    return NextResponse.json(
      { success: false, error: `Too many requests. Try again in ${retryAfter}s.` },
      { status: 429, headers: { 'Retry-After': String(retryAfter) } }
    );
  }
  recent.push(now);
  hits.set(key, recent);
  if (hits.size > 10_000) {
    for (const [k, v] of hits) if (v.every((t) => now - t >= windowMs)) hits.delete(k);
  }
  return null;
}

/** Limits per minute per client IP, overridable via env. */
export const LIMITS = {
  analyze: Number(process.env.RATE_LIMIT_ANALYZE_PER_MIN ?? 10),
  chat: Number(process.env.RATE_LIMIT_CHAT_PER_MIN ?? 20),
  feedback: Number(process.env.RATE_LIMIT_FEEDBACK_PER_MIN ?? 30),
};
