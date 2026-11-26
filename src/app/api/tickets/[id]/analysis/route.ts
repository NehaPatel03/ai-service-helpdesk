import { NextResponse } from 'next/server';
import { aiServiceFetch, errorMessage, errorStatus } from '@/lib/aiService';
import { AIAnalysisResult } from '@/lib/types';

export const dynamic = 'force-dynamic';

/** Latest agent analysis for a ticket (404 when the ticket has never been analysed). */
export async function GET(_request: Request, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const ticketId = parseInt(id, 10);
  if (isNaN(ticketId) || ticketId <= 0) {
    return NextResponse.json({ success: false, error: 'Invalid ticket ID.' }, { status: 400 });
  }
  try {
    const data = await aiServiceFetch<AIAnalysisResult>(`/analyses/latest?ticket_id=${ticketId}`);
    return NextResponse.json({ success: true, data });
  } catch (err) {
    return NextResponse.json({ success: false, error: errorMessage(err) }, { status: errorStatus(err) });
  }
}
