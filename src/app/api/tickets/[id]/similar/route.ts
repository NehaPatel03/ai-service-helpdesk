import { NextResponse } from 'next/server';
import { getTicketById } from '@/lib/db';
import { isPostgresAvailable, pgGetTicketById } from '@/lib/postgres';
import { findSimilarIncidents } from '@/lib/similarity';
import { aiServiceFetch, errorMessage } from '@/lib/aiService';
import { SimilarIncident, TicketCategory, TicketPriority, TicketStatus } from '@/lib/types';

export const dynamic = 'force-dynamic';

interface AIServiceSimilar {
  id: number;
  title: string;
  category: string;
  priority: string;
  status: string;
  resolution: string | null;
  created_at: string | null;
  similarity_score: number | null;
}

export async function GET(
  request: Request,
  { params }: { params: Promise<{ id: string }> }
) {
  try {
    const { id } = await params;
    const ticketId = parseInt(id, 10);

    if (isNaN(ticketId)) {
      return NextResponse.json(
        { success: false, error: 'Invalid ticket ID.' },
        { status: 400 }
      );
    }

    const { searchParams } = new URL(request.url);
    const limitParam = searchParams.get('limit');
    const limit = limitParam ? Math.max(1, Math.min(10, parseInt(limitParam, 10) || 4)) : 4;

    // Preferred: AI service hybrid search over pgvector ticket embeddings + full-text (RRF).
    try {
      const data = await aiServiceFetch<{ results: AIServiceSimilar[] }>(`/tickets/${ticketId}/similar?limit=${limit}`);
      const similar: SimilarIncident[] = data.results.map((r) => ({
        id: r.id,
        title: r.title,
        category: r.category as TicketCategory,
        priority: r.priority as TicketPriority,
        status: r.status as TicketStatus,
        similarityScore: r.similarity_score == null ? null : Math.round(r.similarity_score * 100),
        hasResolution: Boolean(r.resolution && r.resolution.trim().length > 0),
        resolution: r.resolution,
        created_at: r.created_at || '',
      }));
      return NextResponse.json({ success: true, count: similar.length, data: similar, engine: 'ai_service_hybrid' });
    } catch (aiErr) {
      console.warn('AI service similar-ticket search unavailable, using local fallback:', errorMessage(aiErr));
    }

    // Fallback: in-process similarity (used when the AI service is offline).
    const usePg = await isPostgresAvailable();
    const ticket = usePg ? await pgGetTicketById(ticketId) : getTicketById(ticketId);
    if (!ticket) {
      return NextResponse.json(
        { success: false, error: 'Ticket not found.' },
        { status: 404 }
      );
    }
    const similar = await findSimilarIncidents(ticketId, limit);

    return NextResponse.json({
      success: true,
      count: similar.length,
      data: similar,
      engine: 'local_fallback'
    });
  } catch (error) {
    console.error('Failed to find similar incidents:', error);
    return NextResponse.json(
      { success: false, error: errorMessage(error) || 'Failed to detect similar incidents' },
      { status: 500 }
    );
  }
}
