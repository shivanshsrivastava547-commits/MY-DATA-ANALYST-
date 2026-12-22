import { backend } from "@/api/backend";

export interface ReportBlock {
  type: "paragraph" | "bullets" | "table" | "chart" | string;
  id?: string;
  title?: string;
  text?: string;
  items?: string[];
  columns?: Array<{ key: string; label: string; fmt?: string; null_text?: string }>;
  rows?: Array<Record<string, unknown>>;
  chart_type?: string;
  labels?: Array<string | number>;
  series?: Array<{ name: string; values: Array<number | null> }>;
  unit?: string;
}

export interface ReportSection {
  id: string;
  number: string;
  title: string;
  blocks: ReportBlock[];
}

export interface AnalystReport {
  schema_version: number;
  title: string;
  generated_at?: string;
  dataset?: Record<string, unknown>;
  ruleset?: Record<string, unknown>;
  metrics?: Record<string, unknown>;
  dq?: Record<string, unknown>;
  sections: ReportSection[];
}

export async function getReport(jobId: string): Promise<AnalystReport> {
  const res = await backend.get(`/reports/jobs/${encodeURIComponent(jobId)}`);
  return res.data as AnalystReport;
}

export async function fetchReportChart(jobId: string, chartId: string): Promise<Blob> {
  const res = await backend.get(
    `/reports/jobs/${encodeURIComponent(jobId)}/charts/${encodeURIComponent(chartId)}`,
    { responseType: "blob" }
  );
  return res.data as Blob;
}

export async function downloadReportPdf(jobId: string): Promise<void> {
  const res = await backend.get(`/reports/jobs/${encodeURIComponent(jobId)}/pdf`, {
    responseType: "blob",
  });
  const url = window.URL.createObjectURL(new Blob([res.data], { type: "application/pdf" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `report_${jobId.slice(0, 8)}.pdf`;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.URL.revokeObjectURL(url);
}

export async function downloadReportMarkdown(jobId: string): Promise<void> {
  const res = await backend.get(`/reports/jobs/${encodeURIComponent(jobId)}/markdown`, {
    responseType: "blob",
  });
  const url = window.URL.createObjectURL(new Blob([res.data], { type: "text/markdown" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `report_${jobId.slice(0, 8)}.md`;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.URL.revokeObjectURL(url);
}