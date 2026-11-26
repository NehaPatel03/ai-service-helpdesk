export type TicketStatus = 'Open' | 'In Progress' | 'Resolved' | 'Closed';
export type TicketPriority = 'Low' | 'Medium' | 'High' | 'Urgent';
/**
 * Ticket / KB categories. The first group is the original app taxonomy; the second
 * group covers the Phase 0 seed dataset categories (network, email and hardware map
 * onto existing labels). Keep in sync with SEED_CATEGORY_LABELS in scripts/load_seed.py.
 */
export const TICKET_CATEGORIES = [
  'Hardware',
  'Software',
  'Network',
  'Access & Security',
  'Email & Communication',
  'Cloud & Infrastructure',
  'Billing & Accounts',
  'VPN & Access',
  'Software Installation',
  'Account & Password',
  'Database',
  'Performance',
  'Other',
] as const;

export type TicketCategory = (typeof TICKET_CATEGORIES)[number];

export interface Ticket {
  id: number;
  title: string;
  description: string;
  priority: TicketPriority;
  category: TicketCategory;
  status: TicketStatus;
  resolution: string | null;
  ai_summary: string | null;
  ai_cause: string | null;
  ai_solution: string | null;
  ai_suggested_category: string | null;
  ai_suggested_priority: string | null;
  source?: string;
  external_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeArticle {
  id: number;
  title: string;
  category: TicketCategory;
  summary: string;
  content: string;
  tags: string[]; // parsed from JSON string
  created_at: string;
}

export type Confidence = 'low' | 'medium' | 'high';

/** Mirrors ai-service/app/agent/schemas.py `Analysis`. */
export interface Analysis {
  root_cause: string;
  confidence: Confidence;
  suggested_steps: string[];
  related_ticket_ids: number[];
  kb_sources: number[];
}

/** Mirrors ai-service/app/schemas.py `ToolTraceItem`. */
export interface AgentToolTrace {
  step: number;
  tool: string;
  args: Record<string, unknown>;
  latency_ms: number;
  result_count: number | null;
  error: string | null;
}

export interface CitedArticle {
  id: number;
  title: string;
}

export interface RelatedTicketRef {
  id: number;
  title: string;
  status: string | null;
  similarity_score: number | null;
}

export type AgentRunStatus = 'success' | 'max_steps_reached' | 'api_error' | 'validation_failed' | 'fallback';

/**
 * Mirrors ai-service/app/schemas.py `AnalysisResponse`. The camelCase fields are the
 * original contract (also produced by the in-process fallback in lib/ai.ts); the
 * snake_case fields come from the tool-using agent and are optional because the
 * fallback does not produce them.
 */
export interface AIAnalysisResult {
  summary: string;
  suggestedCategory: TicketCategory;
  suggestedPriority: TicketPriority;
  possibleCause: string;
  suggestedSolution: string;
  relevantArticleIds: number[];
  keyTroubleshootingSteps: string[];
  confidence?: Confidence;
  engine?: 'gemini' | 'gemini_agent' | 'heuristic_fallback';

  root_cause?: Analysis['root_cause'] | null;
  suggested_steps?: Analysis['suggested_steps'];
  related_ticket_ids?: Analysis['related_ticket_ids'];
  kb_sources?: Analysis['kb_sources'];
  steps_count?: number | null;
  grounding_valid?: boolean | null;
  valid_schema?: boolean | null;
  agent_run_id?: number | null;
  status?: AgentRunStatus | null;
  latency_ms?: number | null;
  tokens_in?: number | null;
  tokens_out?: number | null;
  trace?: AgentToolTrace[];
  kb_source_details?: CitedArticle[];
  related_ticket_details?: RelatedTicketRef[];
  created_at?: string | null;
}

/** Mirrors ai-service/app/schemas.py `AnalyticsResponse`. */
export interface AnalyticsSummary {
  total_analyses: number;
  analyses_last_7_days: number;
  schema_valid_rate: number | null;
  grounding_valid_rate: number | null;
  fallback_rate: number | null;
  avg_latency_ms: number | null;
  avg_tokens_in: number | null;
  avg_tokens_out: number | null;
  feedback_total: number;
  feedback_helpful: number;
  feedback_not_helpful: number;
  helpful_rate: number | null;
  status_breakdown: Record<string, number>;
  daily: { day: string; analyses: number; schema_valid: number }[];
  excluded_test_runs: number;
}

export interface DashboardStats {
  totalTickets: number;
  openTickets: number;
  inProgressTickets: number;
  resolvedTickets: number;
  closedTickets: number;
  recentTickets: Ticket[];
  priorityBreakdown: { priority: TicketPriority; count: number }[];
  categoryBreakdown: { category: TicketCategory; count: number }[];
}

export interface DatasetPreviewItem {
  external_id: string;
  title: string;
  description: string;
  rawPriority: string;
  priority: TicketPriority;
  rawCategory: string;
  category: TicketCategory;
  status: TicketStatus;
  department?: string;
  affected_service?: string;
}

export interface DatasetImportResult {
  importedCount: number;
  skippedCount: number;
  totalProcessed: number;
  sampleImported: Ticket[];
}

export interface SimilarIncident {
  id: number;
  title: string;
  category: TicketCategory;
  priority: TicketPriority;
  status: TicketStatus;
  similarityScore: number | null; // e.g. 89 for 89%; null = matched by keywords only (no embedding yet)
  hasResolution: boolean;
  resolution: string | null;
  created_at: string;
}

export interface TicketChatMessage {
  id: number;
  ticket_id: number;
  sender: 'user' | 'assistant';
  message: string;
  is_fallback: boolean;
  created_at: string;
}
