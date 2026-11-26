import { NextResponse } from 'next/server';
import { aiServiceFetch, errorMessage, errorStatus } from '@/lib/aiService';
import { rateLimit, LIMITS } from '@/lib/rateLimit';

export const dynamic = 'force-dynamic';

interface FeedbackBody {
  agentRunId?: unknown;
  helpful?: unknown;
  comment?: unknown;
}

export async function POST(request: Request) {
  const limited = rateLimit(request, 'feedback', LIMITS.feedback);
  if (limited) return limited;

  let body: FeedbackBody;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ success: false, error: 'Invalid JSON body' }, { status: 400 });
  }

  const agentRunId = Number(body.agentRunId);
  if (!Number.isInteger(agentRunId) || agentRunId <= 0 || typeof body.helpful !== 'boolean') {
    return NextResponse.json(
      { success: false, error: 'agentRunId (positive integer) and helpful (boolean) are required' },
      { status: 400 }
    );
  }
  const comment = typeof body.comment === 'string' ? body.comment.slice(0, 1000) : undefined;

  try {
    const data = await aiServiceFetch<{ id: number; agent_run_id: number; helpful: boolean }>('/feedback', {
      method: 'POST',
      body: JSON.stringify({ agent_run_id: agentRunId, helpful: body.helpful, comment }),
    });
    return NextResponse.json({ success: true, data }, { status: 201 });
  } catch (err) {
    return NextResponse.json({ success: false, error: errorMessage(err) }, { status: errorStatus(err) });
  }
}
