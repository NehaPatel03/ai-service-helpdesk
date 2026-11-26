'use client';

import React, { useState } from 'react';
import Link from 'next/link';
import {
  BookOpen,
  ChevronDown,
  ChevronUp,
  Link2,
  Loader2,
  ShieldCheck,
  ShieldAlert,
  ThumbsDown,
  ThumbsUp,
  Wrench,
} from 'lucide-react';
import { AIAnalysisResult, Confidence } from '@/lib/types';

const CONFIDENCE_STYLES: Record<Confidence, string> = {
  high: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40',
  medium: 'bg-sky-500/15 text-sky-300 border-sky-500/40',
  low: 'bg-amber-500/15 text-amber-300 border-amber-500/40',
};

const TOOL_LABELS: Record<string, string> = {
  search_kb: 'Searched knowledge base',
  search_similar_tickets: 'Searched similar tickets',
  get_ticket_history: 'Read ticket history',
  suggest_assignee: 'Suggested assignee',
};

export function ConfidenceBadge({ confidence }: { confidence?: Confidence | null }) {
  if (!confidence) return null;
  return (
    <span
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-[11px] font-bold uppercase tracking-wider ${CONFIDENCE_STYLES[confidence]}`}
      title="Agent's self-reported confidence in this diagnosis"
    >
      {confidence} confidence
    </span>
  );
}

type FeedbackState = 'idle' | 'sending' | 'sent' | 'error';

function FeedbackControls({ agentRunId }: { agentRunId?: number | null }) {
  const [state, setState] = useState<FeedbackState>('idle');
  const [choice, setChoice] = useState<boolean | null>(null);
  const [comment, setComment] = useState('');
  const [error, setError] = useState<string | null>(null);

  if (!agentRunId) {
    return <p className="text-[11px] text-slate-500">Feedback is available for analyses produced by the AI agent.</p>;
  }

  const send = async (helpful: boolean) => {
    setChoice(helpful);
    setState('sending');
    setError(null);
    try {
      const res = await fetch('/api/feedback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agentRunId, helpful, comment: comment.trim() || undefined }),
      });
      const data = await res.json();
      if (!res.ok || !data.success) throw new Error(data.error || `Request failed (${res.status})`);
      setState('sent');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not send feedback');
      setState('error');
    }
  };

  if (state === 'sent') {
    return (
      <p className="text-xs text-emerald-300">
        Thanks — marked as {choice ? 'helpful' : 'not helpful'}.
      </p>
    );
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-xs text-slate-400">Was this analysis helpful?</span>
        <button
          onClick={() => send(true)}
          disabled={state === 'sending'}
          aria-label="Helpful"
          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-700 bg-slate-900 hover:border-emerald-500/50 hover:text-emerald-300 text-xs text-slate-300 transition-colors disabled:opacity-50"
        >
          {state === 'sending' && choice === true ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ThumbsUp className="w-3.5 h-3.5" />}
          Yes
        </button>
        <button
          onClick={() => send(false)}
          disabled={state === 'sending'}
          aria-label="Not helpful"
          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-700 bg-slate-900 hover:border-rose-500/50 hover:text-rose-300 text-xs text-slate-300 transition-colors disabled:opacity-50"
        >
          {state === 'sending' && choice === false ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ThumbsDown className="w-3.5 h-3.5" />}
          No
        </button>
      </div>
      <input
        type="text"
        value={comment}
        onChange={(e) => setComment(e.target.value)}
        maxLength={1000}
        placeholder="Optional comment (sent with your vote)"
        className="w-full px-3 py-1.5 bg-slate-950 border border-slate-800 rounded-lg text-xs text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-1 focus:ring-indigo-500"
      />
      {state === 'error' && error && <p className="text-xs text-rose-400">Feedback not sent: {error}</p>}
    </div>
  );
}

export function AgentInsights({ analysis }: { analysis: AIAnalysisResult }) {
  const [traceOpen, setTraceOpen] = useState(false);
  const trace = analysis.trace ?? [];
  const articles = analysis.kb_source_details ?? [];
  const related = analysis.related_ticket_details ?? [];
  const isFallback = analysis.engine === 'heuristic_fallback';

  return (
    <div className="space-y-4">
      {isFallback && (
        <div className="p-3 rounded-2xl bg-amber-950/30 border border-amber-800/40 text-xs text-amber-200">
          The AI agent was unavailable, so this is a keyword-based fallback suggestion. It cites no sources; treat it as a starting point only.
        </div>
      )}

      {/* Cited sources */}
      <div className="p-3.5 rounded-2xl bg-slate-950/80 border border-slate-800 space-y-3">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <span className="text-[11px] font-bold text-cyan-400 uppercase tracking-wider flex items-center gap-1">
            <BookOpen className="w-3 h-3" /> Cited sources
          </span>
          {analysis.grounding_valid != null && (
            <span
              className={`inline-flex items-center gap-1 text-[11px] ${analysis.grounding_valid ? 'text-emerald-300' : 'text-amber-300'}`}
              title="Every cited id was checked against what the agent's tools actually returned"
            >
              {analysis.grounding_valid ? <ShieldCheck className="w-3.5 h-3.5" /> : <ShieldAlert className="w-3.5 h-3.5" />}
              {analysis.grounding_valid ? 'All citations verified' : 'Unverified citations were removed'}
            </span>
          )}
        </div>

        {articles.length === 0 && related.length === 0 ? (
          <p className="text-xs text-slate-500">No knowledge base articles or past tickets were cited.</p>
        ) : (
          <div className="space-y-2">
            {articles.map((a) => (
              <Link
                key={`kb-${a.id}`}
                href={`/knowledge-base?article=${a.id}`}
                className="flex items-center gap-2 text-xs text-slate-200 hover:text-cyan-300 group"
              >
                <span className="font-mono text-cyan-400 bg-cyan-950/60 border border-cyan-800/40 px-1.5 py-0.5 rounded">KB-{a.id}</span>
                <span className="group-hover:underline">{a.title}</span>
              </Link>
            ))}
            {related.map((t) => (
              <Link
                key={`t-${t.id}`}
                href={`/tickets/${t.id}`}
                className="flex items-center gap-2 text-xs text-slate-200 hover:text-indigo-300 group"
              >
                <Link2 className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
                <span className="font-mono text-indigo-300">#{t.id}</span>
                <span className="group-hover:underline truncate">{t.title}</span>
                {t.status && <span className="text-[10px] text-slate-500 shrink-0">{t.status}</span>}
                {t.similarity_score != null && (
                  <span className="text-[10px] text-slate-500 shrink-0">{Math.round(t.similarity_score * 100)}% similar</span>
                )}
              </Link>
            ))}
          </div>
        )}
      </div>

      {/* Agent trace */}
      <div className="rounded-2xl bg-slate-950/80 border border-slate-800">
        <button
          onClick={() => setTraceOpen((o) => !o)}
          aria-expanded={traceOpen}
          className="w-full p-3.5 flex items-center justify-between text-left"
        >
          <span className="text-[11px] font-bold text-violet-300 uppercase tracking-wider flex items-center gap-1">
            <Wrench className="w-3 h-3" /> Agent trace
            <span className="normal-case font-normal text-slate-500 tracking-normal ml-1">
              {trace.length} tool call{trace.length === 1 ? '' : 's'}
              {analysis.steps_count ? ` · ${analysis.steps_count} step${analysis.steps_count === 1 ? '' : 's'}` : ''}
              {analysis.latency_ms != null ? ` · ${(analysis.latency_ms / 1000).toFixed(1)}s` : ''}
              {analysis.tokens_in != null ? ` · ${analysis.tokens_in + (analysis.tokens_out ?? 0)} tokens` : ''}
            </span>
          </span>
          {traceOpen ? <ChevronUp className="w-4 h-4 text-slate-500" /> : <ChevronDown className="w-4 h-4 text-slate-500" />}
        </button>
        {traceOpen && (
          <div className="px-3.5 pb-3.5 space-y-2">
            {trace.length === 0 ? (
              <p className="text-xs text-slate-500">The agent answered without calling any tools.</p>
            ) : (
              <ol className="space-y-2">
                {trace.map((t, i) => (
                  <li key={i} className="p-2.5 rounded-xl bg-slate-900/80 border border-slate-800 text-xs space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-slate-200 font-semibold">
                        <span className="text-slate-500 font-mono mr-1.5">step {t.step}</span>
                        {TOOL_LABELS[t.tool] ?? t.tool}
                      </span>
                      <span className="text-slate-500 shrink-0">
                        {t.error ? 'failed' : t.result_count != null ? `${t.result_count} result${t.result_count === 1 ? '' : 's'}` : 'ok'} · {t.latency_ms} ms
                      </span>
                    </div>
                    <code className="block text-[11px] text-slate-400 font-mono break-all">{t.tool}({JSON.stringify(t.args)})</code>
                    {t.error && <p className="text-rose-400">{t.error}</p>}
                  </li>
                ))}
              </ol>
            )}
            {analysis.valid_schema != null && (
              <p className="text-[11px] text-slate-500">
                Structured output {analysis.valid_schema ? 'passed' : 'failed'} schema validation
                {analysis.status && analysis.status !== 'success' ? ` (status: ${analysis.status.replace(/_/g, ' ')})` : ''}.
              </p>
            )}
          </div>
        )}
      </div>

      {/* Feedback */}
      <div className="p-3.5 rounded-2xl bg-slate-950/80 border border-slate-800">
        <FeedbackControls key={analysis.agent_run_id ?? 'none'} agentRunId={analysis.agent_run_id} />
      </div>
    </div>
  );
}
