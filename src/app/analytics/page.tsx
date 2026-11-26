'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { Activity, AlertTriangle, BarChart3, Loader2, RefreshCw, ThumbsUp } from 'lucide-react';
import { AnalyticsSummary } from '@/lib/types';

const pct = (v: number | null) => (v == null ? '—' : `${(v * 100).toFixed(1)}%`);
const num = (v: number | null, digits = 0) => (v == null ? '—' : v.toFixed(digits));

function StatTile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="p-4 rounded-2xl bg-slate-900/90 border border-slate-800 space-y-1">
      <p className="text-[11px] font-bold text-slate-400 uppercase tracking-wider">{label}</p>
      <p className="text-2xl font-extrabold text-white tabular-nums">{value}</p>
      {hint && <p className="text-[11px] text-slate-500">{hint}</p>}
    </div>
  );
}

export default function AnalyticsPage() {
  const [data, setData] = useState<AnalyticsSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch('/api/analytics');
      const body = await res.json();
      if (!res.ok || !body.success) throw new Error(body.error || `Request failed (${res.status})`);
      setData(body.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load analytics');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    // Initial fetch on mount; state is only set after the request resolves.
    const timer = setTimeout(load, 0);
    return () => clearTimeout(timer);
  }, [load]);

  const maxDaily = Math.max(1, ...(data?.daily.map((d) => d.analyses) ?? [0]));

  return (
    <div className="space-y-6 animate-in fade-in duration-200">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl sm:text-3xl font-extrabold text-white tracking-tight flex items-center gap-2.5">
            <span>AI Analytics</span>
            <span>📈</span>
          </h1>
          <p className="text-sm text-slate-400 mt-1">How the AI agent is performing on real tickets, and what users think of it</p>
        </div>
        <button
          onClick={load}
          disabled={loading}
          className="inline-flex items-center gap-2 px-3 py-1.5 rounded-xl bg-slate-800 hover:bg-slate-700 border border-slate-700 text-xs font-semibold text-slate-200 disabled:opacity-50"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
        </button>
      </div>

      {loading && !data ? (
        <div className="text-center py-16 bg-slate-900/40 rounded-2xl border border-slate-800">
          <Loader2 className="w-8 h-8 text-indigo-400 animate-spin mx-auto mb-3" />
          <p className="text-sm text-slate-400">Loading analytics...</p>
        </div>
      ) : error ? (
        <div role="alert" className="p-5 rounded-2xl bg-rose-950/30 border border-rose-800/50 flex items-start gap-3">
          <AlertTriangle className="w-5 h-5 text-rose-400 shrink-0" />
          <div className="space-y-1">
            <p className="text-sm font-semibold text-rose-200">Analytics unavailable</p>
            <p className="text-xs text-rose-300/80">{error}. The AI service may be offline.</p>
          </div>
        </div>
      ) : data && data.total_analyses === 0 ? (
        <div className="text-center py-16 bg-slate-900/50 rounded-2xl border border-slate-800 space-y-2">
          <BarChart3 className="w-12 h-12 text-slate-600 mx-auto" />
          <h3 className="text-base font-semibold text-slate-300">No analyses yet</h3>
          <p className="text-xs text-slate-500">Open a ticket and click &quot;Analyze with AI&quot; to generate the first one.</p>
        </div>
      ) : data ? (
        <>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <StatTile label="Analyses" value={String(data.total_analyses)} hint={`${data.analyses_last_7_days} in the last 7 days`} />
            <StatTile label="Schema-valid rate" value={pct(data.schema_valid_rate)} hint="Output passed Analysis validation" />
            <StatTile label="Citations verified" value={pct(data.grounding_valid_rate)} hint="All cited ids came from tool results" />
            <StatTile label="Fallback rate" value={pct(data.fallback_rate)} hint="Agent unavailable or failed" />
            <StatTile label="Avg latency" value={data.avg_latency_ms == null ? '—' : `${(data.avg_latency_ms / 1000).toFixed(1)}s`} />
            <StatTile label="Avg tokens" value={`${num(data.avg_tokens_in)} / ${num(data.avg_tokens_out)}`} hint="in / out per analysis" />
            <StatTile label="Feedback" value={String(data.feedback_total)} hint={`${data.feedback_helpful} helpful · ${data.feedback_not_helpful} not helpful`} />
            <StatTile label="Helpful rate" value={pct(data.helpful_rate)} hint={data.feedback_total ? undefined : 'No feedback yet'} />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <div className="p-5 rounded-2xl bg-slate-900/90 border border-slate-800 space-y-4">
              <h2 className="text-sm font-bold text-white flex items-center gap-2">
                <Activity className="w-4 h-4 text-indigo-400" /> Analyses per day (last 14 days)
              </h2>
              {data.daily.length === 0 ? (
                <p className="text-xs text-slate-500">No analyses in the last 14 days.</p>
              ) : (
                <div className="space-y-1.5">
                  {data.daily.map((d) => (
                    <div key={d.day} className="flex items-center gap-3 text-xs">
                      <span className="w-20 text-slate-400 tabular-nums shrink-0">{d.day.slice(5)}</span>
                      <div className="flex-1 h-4 bg-slate-950 rounded">
                        <div
                          className="h-4 rounded bg-indigo-500/70"
                          style={{ width: `${(d.analyses / maxDaily) * 100}%` }}
                          title={`${d.analyses} analyses, ${d.schema_valid} schema-valid`}
                        />
                      </div>
                      <span className="w-16 text-right text-slate-300 tabular-nums shrink-0">
                        {d.analyses} <span className="text-slate-500">({d.schema_valid} ok)</span>
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="p-5 rounded-2xl bg-slate-900/90 border border-slate-800 space-y-4">
              <h2 className="text-sm font-bold text-white flex items-center gap-2">
                <ThumbsUp className="w-4 h-4 text-emerald-400" /> Run outcomes
              </h2>
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-left text-slate-500">
                    <th className="font-semibold pb-2">Status</th>
                    <th className="font-semibold pb-2 text-right">Runs</th>
                    <th className="font-semibold pb-2 text-right">Share</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(data.status_breakdown).map(([status, n]) => (
                    <tr key={status} className="border-t border-slate-800">
                      <td className="py-1.5 text-slate-200">{status.replace(/_/g, ' ')}</td>
                      <td className="py-1.5 text-right text-slate-300 tabular-nums">{n}</td>
                      <td className="py-1.5 text-right text-slate-400 tabular-nums">{pct(n / data.total_analyses)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {data.excluded_test_runs > 0 && (
                <p className="text-[11px] text-slate-500">
                  {data.excluded_test_runs} runs created by automated tests are excluded from these numbers.
                </p>
              )}
            </div>
          </div>
        </>
      ) : null}
    </div>
  );
}
