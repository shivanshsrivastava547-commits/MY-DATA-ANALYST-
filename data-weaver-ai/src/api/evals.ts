import { backend } from "@/api/backend";

export interface EvalScore {
  score: number;
  passed: number;
  total: number;
  failed?: number;
}

export interface EvalRunSummary {
  run_id: string;
  tag?: string;
  created_at?: string;
  versions?: Record<string, string | null>;
  overall: EvalScore;
  by_section: Record<string, EvalScore>;
  by_kind: Record<string, EvalScore>;
  comparison?: {
    baseline_run_id?: string | null;
    delta?: number | null;
    regressions: number;
    improvements: number;
  } | null;
}

export async function listEvalRuns(limit = 20): Promise<{ results_dir: string; runs: EvalRunSummary[] }> {
  const res = await backend.get(`/evals/runs?limit=${limit}`);
  return res.data as { results_dir: string; runs: EvalRunSummary[] };
}

export async function getEvalRun(runId: string): Promise<Record<string, unknown>> {
  const res = await backend.get(`/evals/runs/${encodeURIComponent(runId)}`);
  return res.data as Record<string, unknown>;
}