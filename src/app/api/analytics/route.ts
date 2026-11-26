import { NextResponse } from 'next/server';
import { aiServiceFetch, errorMessage, errorStatus } from '@/lib/aiService';
import { AnalyticsSummary } from '@/lib/types';

export const dynamic = 'force-dynamic';

export async function GET() {
  try {
    const data = await aiServiceFetch<AnalyticsSummary>('/analytics');
    return NextResponse.json({ success: true, data });
  } catch (err) {
    return NextResponse.json({ success: false, error: errorMessage(err) }, { status: errorStatus(err) });
  }
}
