import { backend } from "./backend";

export interface CleaningStep {
  action: string;
  column?: string;
  reason: string;
  value?: unknown;
  missing_count?: number;
  missing_pct?: number;
  total_rows?: number;
  duplicate_count?: number;
  category?: string;
  assessment?: string;
  outlier_count?: number;
  outlier_pct?: number;
  lower_bound?: number;
  upper_bound?: number;
  strip_chars?: string;
  success_rate?: number;
  will_become_null?: number;
  total_values?: number;
  samples?: string[];
  mappings?: Record<string, string>;
  merge_groups?: Record<string, string[]>;
  merge_count?: number;
  dayfirst?: boolean;
}

export async function startAnalysis(
  jobId: string,
  userId?: string,
  columns?: string[]
) {
  const res = await backend.post("/analyze", {
    job_id: jobId,
    user_id: userId,
    columns,
  });

  return res.data as {
    analysis_id: string;
    status?: string;
    cleaning_proposal?: CleaningStep[];
  };
}

export async function approveCleaning(
  analysisId: string,
  steps: CleaningStep[]
) {
  const res = await backend.post(`/analyze/${analysisId}/approve-cleaning`, {
    steps,
  });
  return res.data as {
    analysis_id: string;
    status?: string;
    message?: string;
    cleaning_proposal?: CleaningStep[];
  };
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  code_results?: CodeResult[];
}

export interface CodeResult {
  type: "table" | "number" | "text" | "error" | "none";
  value?: unknown;
  columns?: string[];
  rows?: unknown[][];
}

export async function chatWithAnalysis(
  analysisId: string,
  message: string,
  history: ChatMessage[]
) {
  const res = await backend.post(`/analyze/${analysisId}/chat`, {
    message,
    history,
  });
  return res.data as { reply: string; code_results?: CodeResult[] };
}

export async function getAnalysisResults(analysisId: string) {
  const res = await backend.get(`/analyze/${analysisId}`);
  return res.data as {
    analysis_id: string;
    job_id?: string;
    eda?: unknown;
    charts?: unknown;
    insights?: unknown;
    first_look?: string;
    cleaning_proposal?: CleaningStep[];
  };
}
