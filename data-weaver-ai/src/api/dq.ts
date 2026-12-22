import { backend } from "@/api/backend";

export interface DqIssue {
  issue: string;
  category: string;
  table: string;
  column: string | null;
  count: number;
  pct_of_rows: number;
  severity: "low" | "medium" | "high" | string;
  details: Record<string, unknown>;
  samples: unknown[];
  suggested_fix: string;
}

export interface DqReport {
  version: string;
  generated_at: string;
  tables: Array<{ name: string; rows: number; columns: number }>;
  summary: {
    tables: number;
    issues: number;
    by_severity: Record<string, number>;
    by_category: Record<string, number>;
  };
  issues: DqIssue[];
}

export interface DqResponse {
  job_id: string;
  report: DqReport;
  explanation?: {
    content: { summary?: string; table_notes?: Record<string, string>; priority_fixes?: string[]; caveats?: string[] } | string;
    model?: string;
    fallback?: boolean;
  } | null;
  decisions: Record<string, "pending" | "accepted" | "rejected">;
}

export type DqDecision = "pending" | "accepted" | "rejected";
export type DqExplanation = DqResponse["explanation"];

export async function getJobDq(jobId: string): Promise<DqResponse> {
  const res = await backend.get(`/dq/jobs/${jobId}`);
  return res.data as DqResponse;
}

export async function explainJobDq(jobId: string): Promise<DqResponse["explanation"]> {
  const res = await backend.post(`/dq/jobs/${jobId}/explain`);
  return res.data?.explanation;
}

export async function saveDqDecisions(
  jobId: string,
  decisions: Record<string, DqDecision>
): Promise<Record<string, DqDecision>> {
  const res = await backend.put(`/dq/jobs/${jobId}/decisions`, { decisions });
  return (res.data?.decisions ?? decisions) as Record<string, DqDecision>;
}