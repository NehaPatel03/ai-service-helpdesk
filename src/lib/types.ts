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

export interface AIAnalysisResult {
  summary: string;
  suggestedCategory: TicketCategory;
  suggestedPriority: TicketPriority;
  possibleCause: string;
  suggestedSolution: string;
  relevantArticleIds: number[];
  keyTroubleshootingSteps: string[];
  confidence?: 'low' | 'medium' | 'high';
  engine?: 'gemini' | 'heuristic_fallback';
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
  similarityScore: number; // e.g. 89 for 89%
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
